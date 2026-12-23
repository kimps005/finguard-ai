import type { Metadata } from "next";
import BotScreen from "./bot-screen";

export const metadata: Metadata = { title: "봇 | FinGuard AI" };

export default function BotPage() {
  return <BotScreen />;
}
