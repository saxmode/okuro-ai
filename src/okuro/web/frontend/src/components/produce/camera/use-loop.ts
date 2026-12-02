// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from "react";

const LOOP_MS = 3200;

/** One clock for every preview on the page: a frame of 0..1, looping with a pause at each end. */
export function useLoop(): number {
  const [t, setT] = useState(0);
  useEffect(() => {
    let raf = 0;
    const start = performance.now();
    const tick = (now: number) => {
      const u = ((now - start) % LOOP_MS) / LOOP_MS;
      // 12% hold at the start, the move over 66%, 22% hold at the end: the eye sees both ends
      setT(Math.max(0, Math.min(1, (u - 0.12) / 0.66)));
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);
  return t;
}
