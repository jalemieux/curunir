// Pure helpers for the voice screen on the mobile page (#617). No DOM, no socket: the
// page calls these and paints the result, and tests/js/test_voice_screen.mjs runs them
// in node. Loaded as a plain script (window.VoiceScreen) and also readable by node.
(function (root) {
  // Fold the chat's text frames for the open session into the caption shown while the
  // agent speaks: deltas accumulate, a final replaces, segments after a tool round append.
  function foldCaption(caption, frame) {
    const cur = caption || { text: "", segment: null };
    if (frame.delta) {
      const sameSegment = frame.segment === undefined || frame.segment === cur.segment || cur.segment === null;
      return { text: (sameSegment ? cur.text : cur.text.trimEnd() + " ") + (frame.content || ""), segment: frame.segment ?? cur.segment };
    }
    if (frame.final) {
      const text = frame.content || cur.text;
      return { text: text === "(interrupted)" ? cur.text : text, segment: null };
    }
    return cur;
  }

  // The two timing lines: the user's measurement and the agent's stages.
  function timingLine(firstAudioMs, stages) {
    const parts = [];
    if (typeof firstAudioMs === "number") parts.push(`you stopped → first audio ${(firstAudioMs / 1000).toFixed(1)} s`);
    if (stages && typeof stages.first_audio_chunk_sent === "number") {
      const f = (k) => (typeof stages[k] === "number" ? (stages[k] / 1000).toFixed(1) : null);
      const bits = [["transcript", f("transcript")], ["first text", f("first_text_delta")], ["first audio sent", f("first_audio_chunk_sent")]]
        .filter(([, v]) => v !== null).map(([k, v]) => `${k} ${v}`);
      if (bits.length) parts.push(bits.join(" · ") + " s after speech end");
    }
    return parts;
  }

  // The closing audio frame arrives when synthesis ends, seconds before the phone's
  // speaker is done; the reply is over for the user when its last data slice has played.
  function playbackDone({ closed = false, lastDataSeq = 0, playedSeq = 0 } = {}) {
    return closed && (lastDataSeq === 0 || playedSeq >= lastDataSeq);
  }

  // How long a reply has been awaited, and what the screen should say about it. `elapsedMs` counts
  // from the transcript (or from the last "Keep waiting"); `sinceBeatMs` from the agent's last
  // "thinking" signal, which only exists when `beatSeen`.
  //   working  neutral, counter running
  //   slow     30 s or more: still neutral, says the message is safe
  //   long     3 minutes with the signal still arriving: neutral, offers Stop or Keep waiting
  //   stalled  the signal stopped for 15 s, or 3 minutes with no signal at all: red
  const SLOW_MS = 30000, LONG_MS = 180000, BEAT_LOST_MS = 15000;
  function waitStage({ elapsedMs = 0, beatSeen = false, sinceBeatMs = 0 } = {}) {
    if (beatSeen && sinceBeatMs > BEAT_LOST_MS) return "stalled";
    if (elapsedMs >= LONG_MS) return beatSeen ? "long" : "stalled";
    if (elapsedMs >= SLOW_MS) return "slow";
    return "working";
  }

  // The agent says a first line, then works on tools and answers later as a new spoken turn. The
  // page goes to Ready when the first line's audio ends (the closing audio frame, once the last
  // slice has played), which can be before the turn is over. While a turn is open and the agent's
  // "thinking" beat is still arriving, the screen shows the waiting view, not Ready (#807).
  const BEAT_FRESH_MS = 6000;   // the beat comes about every 4 s
  // After the speech ends: "waiting" if the beat is fresh in an open turn, else "ready".
  function settleView({ inTurn = false, sinceBeatMs = Infinity } = {}) {
    return inTurn && sinceBeatMs <= BEAT_FRESH_MS ? "waiting" : "ready";
  }
  // A beat that arrives on the Ready screen of an open turn takes the screen back to waiting.
  function resumeOnBeat({ inTurn = false, viewKind = "" } = {}) {
    return inTurn && viewKind === "ready";
  }
  // The words of the waiting view after a first spoken line. `clock` is "12 s" or "2 min".
  function resumedWait({ clock = "", slow = false } = {}) {
    return {
      state: "Still working",
      sub: "The agent said its first line and is still working. The answer will be spoken when it is ready. " + clock + " so far."
        + (slow ? " Some answers take a minute or more." : ""),
    };
  }

  const api = { foldCaption, timingLine, playbackDone, waitStage, settleView, resumeOnBeat, resumedWait };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.VoiceScreen = api;
})(typeof window !== "undefined" ? window : globalThis);
