// 채팅 리포트를 먼저 읽을 답변과 접어 둘 근거로 나눈다.
// 경계는 백엔드가 쓰는 마크다운 제목이다: "### 핵심 답변", "### 판단 근거", 그리고
// "**확인된 사실**"·"**다른 가능성과 반대 근거**" 같은 굵은 글씨 라벨 줄.

// 판단 근거 제목. 모델이 쓴 오래된 리포트의 "**근거**", "## 1. 출처:" 같은 변형도 받는다.
const EVIDENCE_HEADING =
  /^(?:#{1,6}[ \t]+|\*\*)(?:\d+[.)][ \t]*)?(?:판단 근거|핵심 근거|근거 공시|공시 근거|근거|출처|인용 공시)(?:[ \t]*\*\*)?[ \t]*[:：]?[ \t]*#*[ \t]*$/mu;
const ANSWER_HEADING = /^(?:\s*#{1,6}[ \t]+|\s*\*\*)핵심 답변(?:\*\*)?[ \t]*[:：]?[ \t]*#*[ \t]*\r?\n/u;
// 답변 영역에 남아 있어도 근거 쪽으로 접는 섹션 (예전 리포트는 이 섹션을 답변 아래에 두었다).
const FOLDED_LABEL = /^\*\*(?:확인된 사실|다른 가능성과 반대 근거)\*\*[ \t]*\r?$/mu;
// 굵은 글씨만 있는 줄은 다음 섹션의 시작이다. "확신 정도: **보통**"처럼 문장 속 굵은 글씨는 아니다.
const LABEL_LINE = /^\*\*[^*\n]+\*\*[ \t]*\r?$/gmu;
const SOURCES_LABEL = "**인용 자료**";
const LIST_ITEM = /^[ \t]*(?:[-*+]|\d+[.)])[ \t]+\S/gmu;
// 검증기가 주장 단위 Drop에 쓰는 근거 태그. 화면에서만 배지로 바꾸고 텍스트는 그대로 둔다.
const TAG = /\[(?:DOC|NEWS|P)-[0-9]+\]/gu;

export type ReportSections = { answer: string; evidence: string; count: number };

function nextLabel(text: string, from: number) {
  LABEL_LINE.lastIndex = from;
  const match = LABEL_LINE.exec(text);
  return match ? match.index : text.length;
}

/** 리포트를 기본으로 보이는 답변과 접힌 근거로 나누고, 근거의 목록 항목 수를 센다. */
export function splitReport(report: string): ReportSections {
  const heading = EVIDENCE_HEADING.exec(report);
  let answer = (heading ? report.slice(0, heading.index) : report).replace(ANSWER_HEADING, "");
  const sources = heading ? report.slice(heading.index + heading[0].length).trim() : "";

  const moved: string[] = [];
  for (let found = FOLDED_LABEL.exec(answer); found; found = FOLDED_LABEL.exec(answer)) {
    const end = nextLabel(answer, found.index + found[0].length);
    moved.push(answer.slice(found.index, end).trim());
    answer = answer.slice(0, found.index) + answer.slice(end);
  }
  // 옮긴 주장 목록 바로 뒤에 출처 목록이 붙으면 한 목록으로 이어지므로 라벨로 끊는다.
  if (moved.length && sources && !/^\*\*[^*\n]+\*\*[ \t]*$/mu.test(sources.split("\n", 1)[0])) {
    moved.push(SOURCES_LABEL);
  }
  const evidence = [...moved, sources].filter(Boolean).join("\n\n");
  return { answer: answer.trim(), evidence, count: evidence.match(LIST_ITEM)?.length ?? 0 };
}

export type TextPart = { text: string; tag: boolean };

/** 문장을 일반 텍스트와 [P-1] 같은 근거 태그로 나눈다. 이어 붙이면 원문과 같다. */
export function splitTags(text: string): TextPart[] {
  const parts: TextPart[] = [];
  let last = 0;
  for (const match of text.matchAll(TAG)) {
    const at = match.index ?? 0;
    if (at > last) parts.push({ text: text.slice(last, at), tag: false });
    parts.push({ text: match[0], tag: true });
    last = at + match[0].length;
  }
  if (last < text.length) parts.push({ text: text.slice(last), tag: false });
  return parts;
}

export function evidenceSummary(count: number) {
  return count > 0 ? `근거 보기 (${count}개)` : "근거 보기";
}
