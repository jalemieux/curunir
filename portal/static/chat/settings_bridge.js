// The portal's way to the Thinking setting: two typed frames over the chat socket, each answered
// by one `settings_snapshot` frame (docs/architecture.md). The host gives `send(frame)` (true when
// the frame was delivered or kept for sending) and passes every incoming frame to handleFrame.
// createThinkingStore calls load() and save(level) and awaits a state, so this turns a frame
// pair into a promise. Calls run one at a time, so a reply is never taken for another call's.
//
// A container without the frames drops them and never answers: the call fails after `waitMs`,
// and the Thinking button stays hidden because the store never gets a first state.

export function createSettingsBridge({ send, getSessionId, waitMs = 8000, setTimer = setTimeout, clearTimer = clearTimeout }) {
  let tail = Promise.resolve();
  let waiter = null;   // {resolve, reject, timer} of the call in flight

  function run(frame) {
    return new Promise((resolve, reject) => {
      const timer = setTimer(() => {
        waiter = null;
        reject(new Error("The agent did not answer. It may need an update."));
      }, waitMs);
      waiter = { resolve, reject, timer };
      if (!send({ ...frame, session_id: getSessionId() })) {
        clearTimer(timer); waiter = null;
        reject(new Error("Not connected."));
      }
    });
  }

  return {
    load: () => enqueue({ type: "settings_request" }),
    save: (level) => enqueue({ type: "set_reasoning", level }),
    // true when the frame was a settings_snapshot (the host stops routing it there)
    handleFrame(msg) {
      if (!msg || msg.type !== "settings_snapshot") return false;
      if (!waiter) return true;   // a late answer to a call that timed out
      const w = waiter; waiter = null; clearTimer(w.timer);
      if (msg.error) w.reject(new Error(msg.error));
      else { const { type, session_id, agent, error, ...body } = msg; w.resolve(body); }
      return true;
    },
  };

  function enqueue(frame) {
    const p = tail.then(() => run(frame));
    tail = p.catch(() => {});
    return p;
  }
}
