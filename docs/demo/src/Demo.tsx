import { loadFont } from "@remotion/google-fonts/SourceSans3";
import React from "react";
import { AbsoluteFill, Easing, interpolate, useCurrentFrame } from "remotion";
import { Block, Card, SESSION, Turn } from "./session";

const { fontFamily } = loadFont("normal", { weights: ["400", "600", "700"], subsets: ["latin", "latin-ext"] });

// Tokens: the same values as .streamlit/config.toml and ui/render.py.
const T = {
  bg: "#FFFFFF",
  subtle: "#F7F8FA",
  border: "#EAEAEC",
  borderStrong: "#E0E0E3",
  text: "#18181B",
  text2: "#3F3F46",
  text3: "#71717A",
  text4: "#A1A1AA",
  accent: "#5B5BF6",
  primary: "#18181B",
  mono: "ui-monospace, SFMono-Regular, Menlo, monospace",
};

export const FPS = 30;
export const WIDTH = 960;
export const HEIGHT = 720;

// ------------------------------------------------------------------ timeline
type Timed = {
  turn: Turn;
  typeStart: number;
  typeEnd: number;
  sendAt: number;
  replyAt: number; // answer or card appears
  cursorStart?: number;
  clickAt?: number;
  resultAt?: number;
  end: number;
};

const SPIN = 30;

function buildTimeline(turns: Turn[]): { items: Timed[]; total: number } {
  let t = 20;
  const items: Timed[] = [];
  for (const turn of turns) {
    const cps = turn.user.length > 80 ? 4 : 2.5;
    const typeStart = t;
    const typeEnd = typeStart + Math.ceil(turn.user.length / cps);
    const sendAt = typeEnd + 8;
    const replyAt = sendAt + SPIN;
    if (turn.kind === "answer") {
      const hold = turn.answer.some((b) => b.kind === "ul") ? 100 : 80;
      items.push({ turn, typeStart, typeEnd, sendAt, replyAt, end: replyAt + hold });
    } else {
      const cursorStart = replyAt + 45;
      const clickAt = cursorStart + 26;
      const resultAt = clickAt + 14;
      items.push({ turn, typeStart, typeEnd, sendAt, replyAt, cursorStart, clickAt, resultAt, end: resultAt + 60 });
    }
    t = items[items.length - 1].end;
  }
  return { items, total: t + 30 };
}

export const TIMELINE = buildTimeline(SESSION);

const fadeIn = (frame: number, at: number) =>
  interpolate(frame, [at, at + 6], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });

// ------------------------------------------------------------------ icons (Material, outlined)
const PersonIcon = () => (
  <svg width={16} height={16} viewBox="0 0 24 24" fill={T.text}>
    <path d="M12 6c1.1 0 2 .9 2 2s-.9 2-2 2-2-.9-2-2 .9-2 2-2m0 10c2.7 0 5.8 1.29 6 2H6c.23-.72 3.31-2 6-2m0-12C9.79 4 8 5.79 8 8s1.79 4 4 4 4-1.79 4-4-1.79-4-4-4zm0 10c-2.67 0-8 1.34-8 4v2h16v-2c0-2.66-5.33-4-8-4z" />
  </svg>
);

const BankIcon = () => (
  <svg width={16} height={16} viewBox="0 0 24 24" fill={T.text}>
    <path d="M6.5 10h-2v7h2v-7zm6 0h-2v7h2v-7zm8.5 9H2v2h19v-2zm-2.5-9h-2v7h2v-7zm-7-6.74L16.71 6H6.29l5.21-2.74m0-2.26L2 6v2h19V6l-9.5-5z" />
  </svg>
);

const Avatar: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <div
    style={{
      width: 32, height: 32, flex: "none", borderRadius: 8, border: `1px solid ${T.borderStrong}`,
      background: T.bg, display: "flex", alignItems: "center", justifyContent: "center",
    }}
  >
    {children}
  </div>
);

// ------------------------------------------------------------------ chat elements
const UserMessage: React.FC<{ text: string; opacity: number }> = ({ text, opacity }) => (
  <div style={{ display: "flex", gap: 12, padding: 16, background: T.subtle, borderRadius: 8, opacity }}>
    <Avatar><PersonIcon /></Avatar>
    <div style={{ paddingTop: 5, lineHeight: 1.6 }}>{text}</div>
  </div>
);

const AssistantMessage: React.FC<{ children: React.ReactNode; opacity: number }> = ({ children, opacity }) => (
  <div style={{ display: "flex", gap: 12, padding: 16, opacity }}>
    <Avatar><BankIcon /></Avatar>
    <div style={{ paddingTop: 5, lineHeight: 1.6, flex: 1, minWidth: 0 }}>{children}</div>
  </div>
);

const Blocks: React.FC<{ blocks: Block[] }> = ({ blocks }) => (
  <>
    {blocks.map((b, i) =>
      b.kind === "p" ? (
        <p key={i} style={{ margin: i === 0 ? 0 : "12px 0 0", whiteSpace: "pre-line" }}>{b.text}</p>
      ) : (
        <ul key={i} style={{ margin: "10px 0 0", paddingLeft: 22 }}>
          {b.items.map((item) => (
            <li key={item} style={{ marginTop: 4 }}>{item}</li>
          ))}
        </ul>
      ),
    )}
  </>
);

const Spinner: React.FC<{ frame: number }> = ({ frame }) => (
  <div style={{ display: "flex", alignItems: "center", gap: 8, color: T.text2 }}>
    <div
      style={{
        width: 14, height: 14, borderRadius: "50%", border: `2px solid ${T.border}`,
        borderTopColor: T.text2, transform: `rotate(${frame * 18}deg)`,
      }}
    />
    Delam ...
  </div>
);

const Field: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
  <div
    style={{
      display: "grid", gridTemplateColumns: "96px 1fr", gap: 16, padding: "8px 0",
      borderTop: `1px solid ${T.border}`,
    }}
  >
    <div style={{ fontSize: 12, lineHeight: "20px", color: T.text3 }}>{label}</div>
    <div style={{ fontSize: 14, lineHeight: "20px", color: T.text }}>{children}</div>
  </div>
);

const Mono: React.FC<{ children: React.ReactNode; muted?: boolean }> = ({ children, muted }) => (
  <span style={{ fontFamily: T.mono, fontSize: 13, color: muted ? T.text2 : T.text, fontVariantNumeric: "tabular-nums" }}>
    {children}
  </span>
);

const Button: React.FC<{ label: string; primary?: boolean; pressed: boolean; cursor?: React.ReactNode }> = ({
  label, primary, pressed, cursor,
}) => (
  <div
    style={{
      position: "relative", height: 36, padding: "0 14px", borderRadius: 8, display: "flex",
      alignItems: "center", fontSize: 14, fontWeight: 600,
      background: primary ? (pressed ? "#3F3F46" : T.primary) : pressed ? T.subtle : T.bg,
      color: primary ? "#FFFFFF" : T.text,
      border: primary ? `1px solid ${T.primary}` : `1px solid ${T.borderStrong}`,
      transform: pressed ? "scale(0.97)" : "none",
    }}
  >
    {label}
    {cursor}
  </div>
);

const Cursor: React.FC<{ progress: number }> = ({ progress }) => {
  // Glides in from the upper right and lands on the centre of the button.
  const x = interpolate(progress, [0, 1], [260, 18]);
  const y = interpolate(progress, [0, 1], [-150, 14]);
  return (
    <svg
      width={18} height={22} viewBox="0 0 18 22"
      style={{ position: "absolute", left: x, top: y, filter: "drop-shadow(0 1px 1px rgba(0,0,0,.3))" }}
    >
      <path d="M1 1l0 16 4.5-4 3 7 3-1.3-3-6.7 6 0z" fill="#FFFFFF" stroke="#18181B" strokeWidth={1.4} strokeLinejoin="round" />
    </svg>
  );
};

const PaymentCard: React.FC<{
  card: Card; frame: number; decision: "approve" | "reject"; cursorStart: number; clickAt: number;
}> = ({ card, frame, decision, cursorStart, clickAt }) => {
  const progress = interpolate(frame, [cursorStart, clickAt], [0, 1], {
    extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: Easing.bezier(0.25, 0.1, 0.25, 1),
  });
  const showCursor = frame >= cursorStart;
  const pressed = frame >= clickAt && frame < clickAt + 6;
  const cursor = showCursor ? <Cursor progress={progress} /> : null;
  return (
    <>
      <div style={{ background: T.bg, border: `1px solid ${T.border}`, borderRadius: 12, padding: 20 }}>
        <div style={{ fontSize: 13, color: T.text3 }}>Plačilo čaka na vašo potrditev</div>
        <div
          style={{
            margin: "4px 0 16px", fontSize: 28, lineHeight: 1.15, fontWeight: 700, color: T.text,
            letterSpacing: "-0.01em", fontVariantNumeric: "tabular-nums",
          }}
        >
          {card.amount}
        </div>
        <Field label="Prejemnik">{card.payee}</Field>
        <Field label="IBAN"><Mono>{card.iban}</Mono></Field>
        <Field label="Namen">{card.purpose}</Field>
        <Field label="Z računa">
          {card.fromName} <Mono muted>{card.fromIban}</Mono>
        </Field>
      </div>
      <div style={{ display: "flex", gap: 12, marginTop: 16 }}>
        <Button label="Odobri" primary pressed={pressed && decision === "approve"} cursor={decision === "approve" ? cursor : null} />
        <Button label="Zavrni" pressed={pressed && decision === "reject"} cursor={decision === "reject" ? cursor : null} />
      </div>
    </>
  );
};

// ------------------------------------------------------------------ composition
export const Demo: React.FC = () => {
  const frame = useCurrentFrame();
  const { items } = TIMELINE;

  const messages: React.ReactNode[] = [];
  let inputText = "";
  let cardOpen = false;

  items.forEach((it, i) => {
    if (frame >= it.typeStart && frame < it.sendAt) {
      const n = Math.floor(interpolate(frame, [it.typeStart, it.typeEnd], [0, it.turn.user.length], {
        extrapolateLeft: "clamp", extrapolateRight: "clamp",
      }));
      inputText = it.turn.user.slice(0, n);
    }
    if (frame < it.sendAt) return;

    messages.push(<UserMessage key={`u${i}`} text={it.turn.user} opacity={fadeIn(frame, it.sendAt)} />);

    if (frame < it.replyAt) {
      messages.push(<AssistantMessage key={`s${i}`} opacity={1}><Spinner frame={frame} /></AssistantMessage>);
      return;
    }
    const turn = it.turn;
    if (turn.kind === "answer") {
      messages.push(
        <AssistantMessage key={`a${i}`} opacity={fadeIn(frame, it.replyAt)}><Blocks blocks={turn.answer} /></AssistantMessage>,
      );
      return;
    }
    if (frame < it.resultAt!) {
      cardOpen = true;
      messages.push(
        <AssistantMessage key={`c${i}`} opacity={fadeIn(frame, it.replyAt)}>
          <PaymentCard card={turn.card} frame={frame} decision={turn.decision} cursorStart={it.cursorStart!} clickAt={it.clickAt!} />
        </AssistantMessage>,
      );
      return;
    }
    messages.push(
      <AssistantMessage key={`r${i}`} opacity={fadeIn(frame, it.resultAt!)}>{turn.result}</AssistantMessage>,
    );
  });

  const started = items.length > 0 && frame >= items[0].sendAt;
  const placeholder = cardOpen ? "Najprej odobrite ali zavrnite plačilo" : "Sporočilo";
  const typing = inputText.length > 0;
  const caretOn = Math.floor(frame / 15) % 2 === 0;

  const MESSAGES_H = HEIGHT - 112;

  return (
    <AbsoluteFill style={{ background: T.bg, fontFamily, color: T.text, fontSize: 15 }}>
      <div style={{ position: "absolute", left: 100, right: 100, top: 0, height: MESSAGES_H, overflow: "hidden" }}>
        {/* Bottom-anchored once the content is taller than the viewport, like a chat that auto-scrolls. */}
        <div style={{ height: "100%", display: "flex", flexDirection: "column", justifyContent: "flex-end" }}>
          <div style={{ minHeight: MESSAGES_H, flexShrink: 0, paddingTop: 36, display: "flex", flexDirection: "column", gap: 16 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 4 }}>
              <div style={{ fontSize: 26, fontWeight: 700, letterSpacing: "-0.01em" }}>banka asistent</div>
              <div style={{ fontSize: 14, color: T.accent }}>Nov pogovor</div>
            </div>
            {!started && (
              <div style={{ fontSize: 14, color: T.text3, lineHeight: 1.5 }}>
                Vprašajte o računih, porabi, preteklih prejemnikih, tečajih ECB ali cenah goriva, ali pa naj
                pripravim plačilo. Vsako plačilo potrdite sami.
              </div>
            )}
            {messages}
          </div>
        </div>
      </div>

      {/* Chat input */}
      <div
        style={{
          position: "absolute", left: 100, right: 100, bottom: 40, height: 56, borderRadius: 8,
          border: `1px solid ${typing ? T.accent : T.border}`, boxShadow: typing ? `0 0 0 1px ${T.accent}` : "none",
          background: T.subtle, display: "flex", alignItems: "center", padding: "0 16px", fontSize: 14,
        }}
      >
        <div style={{ flex: 1, color: typing ? T.text : T.text4, whiteSpace: "nowrap", overflow: "hidden" }}>
          {/* Keep the end of a long message visible while typing, like a scrolling input. */}
          {typing ? (inputText.length > 96 ? inputText.slice(-96) : inputText) : placeholder}
          {typing ? (
            <span style={{ borderRight: `1.5px solid ${caretOn ? T.text : "transparent"}`, marginLeft: 1 }} />
          ) : null}
        </div>
        <div
          style={{
            width: 32, height: 32, borderRadius: 6, background: typing ? T.primary : "#EEEEF0",
            display: "flex", alignItems: "center", justifyContent: "center",
          }}
        >
          <svg width={14} height={14} viewBox="0 0 24 24" fill={typing ? "#FFFFFF" : T.text4}>
            <path d="M4 12l1.41 1.41L11 7.83V20h2V7.83l5.58 5.59L20 12l-8-8-8 8z" />
          </svg>
        </div>
      </div>

      <div style={{ position: "absolute", right: 100, bottom: 14, fontSize: 11, color: T.text4 }}>
        Rendered replay of a recorded session (gpt-5.4-mini); answers verbatim
      </div>
    </AbsoluteFill>
  );
};
