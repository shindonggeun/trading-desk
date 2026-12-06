import { createRoot } from "react-dom/client";
import "pretendard/dist/web/variable/pretendardvariable-dynamic-subset.css";
import "../src/styles.css";
import LiquidationPanel from "../src/components/LiquidationPanel";

// #1269 청산 카드만 그린다 — /api/crypto/liquidations 응답은 브라우저 시험(page.route)이 준다
export function mount(host: HTMLElement) {
  createRoot(host).render(<div className="card"><LiquidationPanel /></div>);
}
