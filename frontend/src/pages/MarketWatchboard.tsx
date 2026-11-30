import { api } from "../api";
import MarketDiagnosis from "../components/MarketDiagnosis";
import MarketWatchboardScreen from "../components/MarketWatchboardScreen";

export default function MarketWatchboard() {
  return <MarketWatchboardScreen load={api.marketWatchboard} diagnosis={<MarketDiagnosis load={api.marketDiagnosis} />} />;
}
