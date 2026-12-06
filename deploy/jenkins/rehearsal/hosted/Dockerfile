FROM jenkins/jenkins:lts-jdk21@sha256:161ec15b027ea80911256552191034bf2aaede1aa39dd06ca1fef60d9b585be5
USER jenkins
COPY plugins.txt /usr/share/jenkins/ref/td-plugins.txt
# Every plugin, transitive ones included, is pinned so upstream releases cannot change the rehearsal (#1289).
# The build fails if the installed set differs from the pinned list in any name or version.
RUN set -eu; \
    jenkins-plugin-cli --plugin-file /usr/share/jenkins/ref/td-plugins.txt --latest false; \
    cd /usr/share/jenkins/ref/plugins; \
    grep -v '^#' ../td-plugins.txt | sort > /tmp/td-plugins-want; \
    for f in *.jpi; do \
        printf '%s:%s\n' "${f%.jpi}" "$(unzip -p "$f" META-INF/MANIFEST.MF | tr -d '\r' | sed -n 's/^Plugin-Version: //p')"; \
    done | sort > /tmp/td-plugins-got; \
    diff /tmp/td-plugins-want /tmp/td-plugins-got; \
    rm -- /tmp/td-plugins-want /tmp/td-plugins-got
COPY init.groovy /usr/share/jenkins/ref/init.groovy.d/90-controller-fixture.groovy
COPY pipeline.groovy competitor.groovy backend-handoff.groovy backend-rehearsal.groovy /opt/td-rehearsal/
