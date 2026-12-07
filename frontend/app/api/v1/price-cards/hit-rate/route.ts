import { forwardJson, hasValidPin, privateResponse } from "../../../../../lib/backend-proxy.ts";

export const dynamic = "force-dynamic";

export async function GET(request: Request): Promise<Response> {
  if (!hasValidPin(request)) return privateResponse("Unauthorized", 401);
  const params = new URL(request.url).searchParams;
  const days = params.get("days") ?? "90";
  const stockCode = params.get("stock_code");
  if (!["30", "90", "all"].includes(days) || (stockCode !== null && !/^[0-9A-Za-z]{6}$/.test(stockCode))) {
    return privateResponse("조회 기간과 종목 코드를 확인해 주세요.", 422);
  }
  const query = new URLSearchParams({ days });
  if (stockCode !== null) query.set("stock_code", stockCode);
  return forwardJson(request, `/api/v1/price-cards/hit-rate?${query}`, {
    failure: "카드 적중률을 불러올 수 없습니다.",
    unreachable: "카드 적중률 서버에 연결할 수 없습니다.",
  });
}
