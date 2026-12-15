/**
 * Chat conversations as this browser shows them (the site also logs each question and answer, which
 * visitors are told above the chat box; that log is separate from this).
 *
 * The request lives here, not in the Ask page, so an answer that arrives while the visitor is on
 * another tab (Overview, Graph...) is still saved and shown when they come back. Conversations are
 * per profile, survive reloads and new browser tabs, and are cleared after a day without use.
 */
import { useSyncExternalStore } from "react";
import { api, ApiError, postStream } from "./api";
import type { AnswerSection, ChatAnswer } from "./types";

// ``partial``: an answer still being written (never kept across a reload).
export interface Msg { role: "user" | "assistant"; content: string; answer?: ChatAnswer; partial?: boolean }
interface ChatState { msgs: Msg[]; busy: boolean; error: string }

const TTL_MS = 24 * 3600 * 1000;
const key = (slug: string) => `vc_chat_${slug}`;
const states = new Map<string, ChatState>();
const listeners = new Set<() => void>();

function load(slug: string): Msg[] {
  try {
    const raw = JSON.parse(localStorage.getItem(key(slug)) || "null");
    if (raw && Date.now() - raw.at < TTL_MS && Array.isArray(raw.msgs)) return raw.msgs.filter((m: Msg) => !m.partial);
  } catch { /* unreadable: start fresh */ }
  localStorage.removeItem(key(slug));
  return [];
}

function save(slug: string, msgs: Msg[]) {
  try {
    if (msgs.length) localStorage.setItem(key(slug), JSON.stringify({ at: Date.now(), msgs: msgs.slice(-40) }));
    else localStorage.removeItem(key(slug));
  } catch { /* storage full or blocked: the chat still works for this visit */ }
}

function get(slug: string): ChatState {
  let s = states.get(slug);
  if (!s) { s = { msgs: load(slug), busy: false, error: "" }; states.set(slug, s); }
  return s;
}

function set(slug: string, patch: Partial<ChatState>) {
  const next = { ...get(slug), ...patch };
  states.set(slug, next);
  save(slug, next.msgs);
  listeners.forEach((l) => l());
}

/** The last few question/answer pairs, sent with each question so follow-ups keep their context. */
export function recentTurns(msgs: Msg[], n = 3) {
  const turns: { question: string; answer: string; question_type: string }[] = [];
  msgs.forEach((m, i) => {
    const prev = msgs[i - 1];
    if (m.role === "assistant" && m.answer && !m.partial && prev?.role === "user") {
      turns.push({ question: prev.content, answer: m.answer.sections.map((s) => s.text).join(" ").slice(0, 6000),
                   question_type: m.answer.question_type });
    }
  });
  return turns.slice(-n);
}

export async function sendQuestion(slug: string, question: string, retry = false) {
  const s = get(slug);
  if (!question.trim() || s.busy) return;
  // Retry: the question is already the last message (its answer was interrupted).
  const before = retry ? s.msgs.slice(0, -1) : s.msgs;
  const asked: Msg[] = [...before, { role: "user", content: question }];
  set(slug, { msgs: asked, busy: true, error: "" });
  const body = { question, history: recentTurns(before) };
  let qtype = "";
  const show = (sections: AnswerSection[] | null) => set(slug, { msgs: sections ? [...asked, {
    role: "assistant", content: "", partial: true,
    answer: { question_type: qtype, mode: "llm", sections, warnings: [], follow_ups: [] } as ChatAnswer }] : asked });
  try {
    let final: ChatAnswer | null = null;
    try {
      // The answer appears as it is written; each sentence only once its sources are checked.
      await postStream(`/api/persons/${slug}/chat/stream`, body, (e) => {
        if (e.t === "start") qtype = String(e.question_type || "");
        else if (e.t === "partial") show(e.sections as AnswerSection[]);
        else if (e.t === "reset") show(null);
        else if (e.t === "done") final = e.answer as ChatAnswer;
      });
    } catch (e) {
      // An older server without streaming: ask the plain way. Anything else is a real error.
      if (!(e instanceof ApiError && (e.status === 404 || e.status === 405))) throw e;
    }
    if (!final) final = await api.post<ChatAnswer>(`/api/persons/${slug}/chat`, body);
    set(slug, { msgs: [...asked, { role: "assistant", content: "", answer: final }], busy: false });
  } catch (e) {
    set(slug, { msgs: asked, busy: false, error: (e as Error).message });
  }
}

export function newChat(slug: string) {
  if (!get(slug).busy) set(slug, { msgs: [], error: "" });
}

export function useChat(slug: string): ChatState {
  return useSyncExternalStore((l) => { listeners.add(l); return () => listeners.delete(l); }, () => get(slug));
}
