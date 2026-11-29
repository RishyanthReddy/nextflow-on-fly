const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
const DWELL_MS = 850;
const DWELL_RADIUS = 0.028;
const FOCUS_MS = 700;

function readHand(landmarks) {
  const thumb = landmarks[4];
  const index = landmarks[8];
  return {
    point: { x: 1 - index.x, y: index.y },
    pinch: {
      x: 1 - (index.x + thumb.x) / 2,
      y: (index.y + thumb.y) / 2,
    },
    ratio: distance(thumb, index) / Math.max(distance(landmarks[0], landmarks[9]), 0.001),
  };
}

function toPointer(point) {
  return {
    x: clamp((point.x - 0.15) / 0.7, 0, 1),
    y: clamp((point.y - 0.15) / 0.7, 0, 1),
  };
}

export function createGestureTracker() {
  let grab, lastSpan, blocked, pointer, dwell;

  return function update(landmarks, now) {
    const hands = landmarks.map(readHand);
    if (hands.length === 2) {
      dwell = undefined;
      grab = pointer = undefined;
      blocked = true;
      const bothPinching = hands.every((hand) => hand.ratio < (lastSpan ? 0.43 : 0.29));
      const span = bothPinching ? distance(hands[0].pinch, hands[1].pinch) : 0;
      const zoom = span > 0.035 && lastSpan ? clamp(lastSpan / span, 0.9, 1.1) : 1;
      lastSpan = span > 0.035 ? span : undefined;
      return { mode: lastSpan ? "zoom" : "two-hands", zoom };
    }

    lastSpan = undefined;
    const [hand] = hands;
    if (!hand) {
      dwell = undefined;
      blocked ||= Boolean(grab);
      grab = pointer = undefined;
      return { mode: "idle" };
    }
    if (blocked) {
      if (hand.ratio < 0.43) return { mode: "idle" };
      blocked = false;
    }
    if (grab && hand.ratio >= 0.43) {
      const focused = grab.focused;
      grab = undefined;
      pointer = hand.point;
      const aim = toPointer(pointer);
      dwell = focused ? { center: aim, started: now, fired: true } : undefined;
      return { mode: "aim", pointer: aim };
    }
    if (!grab && hand.ratio < 0.29) {
      grab = { aim: pointer ?? hand.point, origin: hand.pinch, previous: hand.pinch, started: now, moving: false, focused: false };
    }
    if (grab) {
      dwell = undefined;
      const aim = toPointer(grab.aim);
      if (grab.focused) return { mode: "focus", pointer: aim, progress: 1 };
      grab.moving ||= distance(grab.origin, hand.pinch) > 0.025;
      if (grab.moving) {
        const orbit = {
          dx: clamp(hand.pinch.x - grab.previous.x, -0.055, 0.055),
          dy: clamp(hand.pinch.y - grab.previous.y, -0.055, 0.055),
        };
        grab.previous = hand.pinch;
        return { mode: "rotate", orbit };
      }
      const progress = Math.min(1, (now - grab.started) / FOCUS_MS);
      if (progress < 1) return { mode: "pinch", pointer: aim, progress };
      grab.focused = true;
      return { mode: "focus", pointer: aim, progress, focus: aim };
    }
    pointer = pointer ? {
      x: pointer.x + (hand.point.x - pointer.x) * 0.45,
      y: pointer.y + (hand.point.y - pointer.y) * 0.45,
    } : hand.point;
    const aim = toPointer(pointer);
    if (!dwell || distance(dwell.center, aim) > DWELL_RADIUS) {
      dwell = { center: aim, started: now, fired: false };
    }
    if (dwell.fired) return { mode: "aim", pointer: aim, progress: 1 };
    const progress = Math.min(1, (now - dwell.started) / DWELL_MS);
    if (progress < 1) return { mode: "aim", pointer: aim, progress };
    dwell.fired = true;
    return { mode: "aim", pointer: aim, progress, pick: aim };
  };
}
