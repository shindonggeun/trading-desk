#!/usr/bin/env bash
# Vault(KV v2)의 배포 env 를 읽어 compose --env-file 용 파일을 만든다 (docs/deploy.md 2절 · docs/security.md §5).
# Jenkins deploy agent 에서 Jenkinsfile.deploy-common.groovy 가 부른다.
#
#   VAULT_BASE=<주소> VAULT_PATH=kv/trading-desk/backend/prod/env ENV_FILE=<출력 파일> COMPOSE_FILES="<compose.yml> ..." \
#   VAULT_ROLE_ID=<...> VAULT_SECRET_ID=<...> [VAULT_AUTH_PATH=approle] scripts/jenkins/vault-env.sh
#   --check: 같은 읽기와 검증을 하며 ENV_FILE 없이 실행할 수 있다. 토큰 폐기까지 성공해야 통과한다.
#
# - 값은 표준 출력 · 로그 · 명령 인자에 나오지 않는다. set +x 이고 AppRole 자격과 토큰은 표준입력으로 curl 에 넘긴다. 키 이름 · 개수만 찍는다.
# - compose 파일이 ${KEY...} 로 쓰는 키만 쓴다. ${KEY:?} 필수 키가 없거나 비면 멈춘다.
# - 값에 작은따옴표 · 역슬래시 · 줄바꿈이 있으면 멈춘다. 파일을 KEY='value' 로 쓰고 compose 는 작은따옴표 안을 글자 그대로 읽지만($ 도 그대로),
#   역슬래시 뒤 따옴표는 이스케이프로 볼 수 있어 값이 닫히지 않고 다음 줄을 삼킬 수 있다.
# - Vault 에 닿지 못하면(봉인 · 네트워크 · 권한) 0 이 아닌 값으로 끝난다. 부르는 쪽은 아무것도 바꾸기 전에 멈춘다 — 실행 중인 컨테이너는 그대로다.
# - 로그인 토큰은 끝날 때(성공 · 실패 모두) revoke-self 로 폐기한다.
set +x
set -euo pipefail
umask 077

CHECK_ONLY=0
case "$#:${1:-}" in
  0:) : "${ENV_FILE:?ENV_FILE}" ;;
  1:--check) CHECK_ONLY=1 ;;
  *) echo "사용법: $0 [--check]" >&2; exit 2 ;;
esac
: "${VAULT_BASE:?VAULT_BASE (Jenkins 전역 env VAULT_ADDR)}" "${VAULT_PATH:?VAULT_PATH}"
: "${COMPOSE_FILES:?COMPOSE_FILES}" "${VAULT_ROLE_ID:?VAULT_ROLE_ID}" "${VAULT_SECRET_ID:?VAULT_SECRET_ID}"
AUTH_PATH="${VAULT_AUTH_PATH:-approle}"
VAULT_BASE="${VAULT_BASE%/}"
case "$VAULT_BASE" in https://*) ;; *) echo "VAULT_BASE 는 https:// 여야 한다 — AppRole 자격이 평문으로 나가지 않게" >&2; exit 1 ;; esac
case "$VAULT_PATH" in */*/*) ;; *) echo "VAULT_PATH 는 <mount>/<경로> 여야 한다: $VAULT_PATH" >&2; exit 1 ;; esac
API_PATH="${VAULT_PATH%%/*}/data/${VAULT_PATH#*/}"   # KV v2: kv/a/b → kv/data/a/b

# 배포 시 파이프라인이 단계 시작 · finally 에서 정리하는 .deploy-secrets 아래에 임시 파일을 둔다.
# 검증만 할 때는 TMPDIR 아래에 Compose 키 목록만 둔다. Vault 응답은 파이프와 셸 메모리로 처리한다.
if [ "$CHECK_ONLY" = 1 ]; then
  WORK="$(mktemp -d)"
else
  mkdir -p "$(dirname "$ENV_FILE")"
  WORK="$(mktemp -d -p "$(dirname "$ENV_FILE")")"
fi
# 변수를 상속받았더라도 새 토큰과 응답 원문은 자식 프로세스 환경에 내보내지 않는다.
unset TOKEN check_secret
TOKEN=
cleanup() {
  local rc=$? status
  # A TERM during cleanup cannot be reported as a successful check.
  trap 'rc=143' TERM
  if [ -n "$TOKEN" ]; then
    if ! status="$(printf 'X-Vault-Token: %s\n' "$TOKEN" \
         | curl -q -sS -o /dev/null --write-out '%{http_code}' --connect-timeout 5 --max-time 10 \
             --header @- -X POST "$VAULT_BASE/v1/auth/token/revoke-self")" || [[ "$status" != 2[0-9][0-9] ]]; then
      echo "Vault 로그인 토큰 폐기를 확인하지 못했다" >&2
      if [ "$CHECK_ONLY" = 1 ] && [ "$rc" = 0 ]; then rc=1; fi
    fi
  fi
  rm -rf "$WORK"
  if [ "$CHECK_ONLY" = 1 ] && [ "$rc" = 0 ]; then
    echo "Vault $VAULT_PATH 읽기 · compose 필수 키 · 토큰 폐기 확인"
  fi
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 143' TERM

# compose 파일이 쓰는 키(주석 줄은 뺀다)와 그중 필수(${KEY:?})
# shellcheck disable=SC2086  # COMPOSE_FILES 는 공백으로 나눈 목록이다
grep -hvE '^[[:space:]]*#' $COMPOSE_FILES | grep -oE '\$\{[A-Za-z_][A-Za-z0-9_]*' | cut -c3- | sort -u > "$WORK/used"
# shellcheck disable=SC2086
grep -hvE '^[[:space:]]*#' $COMPOSE_FILES | grep -oE '\$\{[A-Za-z_][A-Za-z0-9_]*:\?' | sed 's/^..//; s/:?$//' | sort -u > "$WORK/required"
[ -s "$WORK/used" ] || { echo "compose 파일에서 \${KEY} 를 하나도 찾지 못했다: $COMPOSE_FILES" >&2; exit 1; }

vault_login() {
  if ! jq -n '{role_id: env.VAULT_ROLE_ID, secret_id: env.VAULT_SECRET_ID}' \
       | curl -q -sS --fail --connect-timeout 10 --max-time 30 -X POST --data @- \
           "$VAULT_BASE/v1/auth/$AUTH_PATH/login"; then
    echo "Vault 로그인 실패($VAULT_BASE, auth/$AUTH_PATH) — 배포하지 않는다. 운영 컨테이너는 그대로다" >&2
    return 1
  fi
}

if [ "$CHECK_ONLY" = 1 ]; then
  TOKEN="$(vault_login | jq -r '.auth.client_token // empty')"
else
  if ! vault_login > "$WORK/login.json"; then
    # A transfer error can follow a complete login body. Revoke an identifiable token, then stop.
    TOKEN="$(jq -rs 'select(length == 1) | .[0].auth.client_token | strings
      | select(length > 0 and (test("[[:cntrl:]]") | not))' "$WORK/login.json" 2>/dev/null)" || TOKEN=
    exit 1
  fi
  TOKEN="$(jq -r '.auth.client_token // empty' "$WORK/login.json")"
  rm -f "$WORK/login.json"
fi
[ -n "$TOKEN" ] || { echo "Vault 로그인 응답에 토큰이 없다 — 배포하지 않는다" >&2; exit 1; }

vault_read() {
  if ! printf 'X-Vault-Token: %s\n' "$TOKEN" \
       | curl -q -sS --fail --connect-timeout 10 --max-time 30 --header @- "$VAULT_BASE/v1/$API_PATH"; then
    echo "Vault 에서 $VAULT_PATH 를 읽지 못했다(없음 · 권한) — 배포하지 않는다. 운영 컨테이너는 그대로다" >&2
    return 1
  fi
}

if [ "$CHECK_ONLY" = 1 ]; then
  check_secret="$(vault_read)"
else
  vault_read > "$WORK/secret.json"
fi

jq_secret() {
  if [ "$CHECK_ONLY" = 1 ]; then
    printf '%s' "$check_secret" | jq "$@"
  else
    jq "$@" "$WORK/secret.json"
  fi
}

jq_secret -e '.data.data | type == "object" and length > 0' > /dev/null \
  || { echo "$VAULT_PATH 가 비었거나 KV v2 형식이 아니다" >&2; exit 1; }

# 형식 검사 — 걸린 키의 이름만 찍는다(이름 형식이 틀린 키는 이름도 찍지 않는다: 값을 키 자리에 붙여 넣은 실수일 수 있다)
bad="$(jq_secret -r '([39] | implode) as $q | .data.data | to_entries[]
  | select((.key | test("^[A-Za-z_][A-Za-z0-9_]*$") | not) or (.value | type != "string")
           or (.value | contains($q) or contains("\\") or contains("\n") or contains("\r")))
  | if (.key | test("^[A-Za-z_][A-Za-z0-9_]*$")) then .key else "(이름 형식이 틀린 키)" end')"
if [ -n "$bad" ]; then
  echo "Vault $VAULT_PATH 에 쓸 수 없는 값이 있다(문자열이 아님 · 작은따옴표 · 역슬래시 · 줄바꿈): ${bad//$'\n'/ }" >&2
  exit 1
fi

jq_secret -r '.data.data | to_entries[] | select(.value != "") | .key' | sort -u > "$WORK/present"
missing="$(comm -23 "$WORK/required" "$WORK/present" | tr '\n' ' ')"
[ -z "${missing// }" ] || { echo "Vault $VAULT_PATH 에 필수 키가 없거나 비었다: $missing" >&2; exit 1; }

if [ "$CHECK_ONLY" = 1 ]; then exit 0; fi

# Stage privately on the destination filesystem. Publish only after rendering and permission setting succeed.
jq -r --rawfile used "$WORK/used" '
  ([39] | implode) as $q
  | ($used | split("\n") | map(select(. != ""))) as $u
  | .data.data | to_entries | map(select(.key | IN($u[]))) | sort_by(.key)[]
  | .key + "=" + $q + .value + $q' "$WORK/secret.json" > "$WORK/env"
chmod 600 "$WORK/env"
mv -fT -- "$WORK/env" "$ENV_FILE"

echo "Vault $VAULT_PATH → env 파일 $(wc -l < "$ENV_FILE" | tr -d ' ')개 키"
unused="$(comm -13 "$WORK/used" "$WORK/present" | tr '\n' ' ')"
[ -z "${unused// }" ] || echo "compose 가 쓰지 않아 넣지 않은 키: $unused"
echo "Vault 에 없어 compose 기본값을 쓰는 키: $(comm -23 "$WORK/used" "$WORK/present" | wc -l | tr -d ' ')개"
