"use client";

import { Children, type ReactNode } from "react";
import { ChevronDown } from "lucide-react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { evidenceSummary, splitReport, splitTags } from "../lib/report-sections";

// 근거 태그는 텍스트에 그대로 두고 화면에서만 작은 배지로 보여 준다.
function withTagBadges(children: ReactNode): ReactNode {
  return Children.map(children, (child) => typeof child !== "string" ? child
    : splitTags(child).map(({ text, tag }, index) => tag ? <span className="evidence-tag" key={index}>{text}</span> : text));
}

const markdownComponents: Components = {
  table: ({ children }) => <div className="table-scroll"><table>{children}</table></div>,
  p: ({ children }) => <p>{withTagBadges(children)}</p>,
  li: ({ children }) => <li>{withTagBadges(children)}</li>,
};

function ReportMarkdown({ content }: { content: string }) {
  return (
    <div className="markdown">
      <Markdown remarkPlugins={[remarkGfm]} disallowedElements={["img"]} components={markdownComponents}>
        {content}
      </Markdown>
    </div>
  );
}

export default function ReportBody({ report }: { report: string }) {
  const { answer, evidence, count } = splitReport(report);
  return (
    <>
      {answer && (
        <div className="report-section">
          <h3>핵심 답변</h3>
          <ReportMarkdown content={answer} />
        </div>
      )}
      {evidence && (
        // 근거는 기본으로 접어 둔다. 답변이 비어 있으면 볼 것이 근거뿐이라 펼친다.
        <details className="report-evidence" open={!answer}>
          <summary>
            <span>{evidenceSummary(count)}</span>
            <ChevronDown className="report-evidence-chevron" size={16} aria-hidden="true" />
          </summary>
          <ReportMarkdown content={evidence} />
        </details>
      )}
    </>
  );
}
