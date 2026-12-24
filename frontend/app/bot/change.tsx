import { changeText, direction } from "../../lib/bot";
import type { DecimalString } from "../../lib/chat-stream";

export default function Change({ value }: { value: DecimalString | null }) {
  if (value === null) return <span className="delta">-</span>;
  return <span className="delta" data-direction={direction(value)}>{changeText(value)}</span>;
}
