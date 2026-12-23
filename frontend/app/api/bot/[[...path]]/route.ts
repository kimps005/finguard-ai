import { checkPin, fetchBackend, isJson, isSameOrigin, privateResponse } from "../../../../lib/backend-proxy.ts";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const FAILURE = "봇 정보를 불러올 수 없습니다.";
const MAX_BODY = 16_384;
// 이 목록에 없는 경로와 방법은 백엔드로 가지 않는다.
const ROUTES: [method: string, path: RegExp][] = [
  ["GET", /^$/], ["PUT", /^power$/], ["PUT", /^settings$/], ["POST", /^run$/], ["POST", /^restart$/],
  ["POST", /^fills$/], ["DELETE", /^fills\/[1-9]\d{0,17}$/],
];

type Context = { params: { path?: string[] } };

async function handle(request: Request, { params }: Context): Promise<Response> {
  const denied = checkPin(request);
  if (denied) return denied;
  const path = (params.path ?? []).join("/");
  if (!ROUTES.some(([method, pattern]) => method === request.method && pattern.test(path))) {
    return privateResponse("없는 주소입니다.", 404);
  }
  const init: RequestInit = { method: request.method };
  if (request.method !== "GET") {
    if (!isSameOrigin(request)) return privateResponse("다른 사이트에서 보낸 요청은 받지 않습니다.", 403);
    const body = await request.text();
    if (body.length > MAX_BODY) return privateResponse("보낸 내용이 너무 깁니다.", 413);
    if (body) {
      init.body = body;
      init.headers = { "Content-Type": "application/json" };
    }
  }

  let upstream: Response;
  try {
    upstream = await fetchBackend(request, path ? `/api/v1/bot/${path}` : "/api/v1/bot", init);
  } catch {
    return privateResponse("봇 서버에 연결할 수 없습니다. 사이트를 다시 켜 주세요.", 502);
  }
  if (upstream.ok && upstream.body && isJson(upstream)) {
    return new Response(upstream.body, { headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
  }
  // 백엔드가 사용자에게 보이려고 쓴 거절 이유만 넘긴다. 다른 오류 본문은 버린다.
  if ([404, 409, 422, 503].includes(upstream.status) && isJson(upstream)) {
    const problem: { message?: unknown } | null = await upstream.json().catch(() => null);
    if (typeof problem?.message === "string") return privateResponse(problem.message.slice(0, 300), upstream.status);
    if (upstream.status === 422) return privateResponse("입력한 값이 정해진 범위를 벗어났습니다.", 422);
  } else {
    await upstream.body?.cancel();
  }
  return privateResponse(FAILURE, 502);
}

export { handle as GET, handle as PUT, handle as POST, handle as DELETE };
