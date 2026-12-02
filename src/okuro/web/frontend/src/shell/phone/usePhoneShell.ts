// SPDX-License-Identifier: Apache-2.0
/**
 * WHEN THE FRAME TAKES ITS PHONE FORM — the owner ruled option A, 2026-09-25.
 *
 * TWO CONDITIONS, AND THE SECOND IS WHY THIS IS NOT `useIsMobile`.
 *
 *   (max-width: 767px)                         portrait phones, and a desktop
 *                                              window dragged below Tailwind `md`
 *   (pointer: coarse) and (max-height: 500px)  a phone held LANDSCAPE — 844x390
 *                                              is wider than `md`, and there the
 *                                              five-bar plane leaves ~470px of
 *                                              content under 390px of height
 *
 * `useIsMobile` stays width-only on purpose: `SidePanel` pairs it with
 * `MobilePanelTrigger`'s `md:hidden`, and those two must agree or a rail
 * becomes unreachable. The frame has no such pairing, so it can ask the better
 * question. A landscape phone therefore gets the phone FRAME with DESKTOP page
 * layouts inside it (844px of width), which is the combination that fits.
 */
import { useEffect, useState } from "react";

export const PHONE_QUERY = "(max-width: 767px), (pointer: coarse) and (max-height: 500px)";

export function usePhoneShell(): boolean {
  const [phone, setPhone] = useState<boolean>(() => {
    if (typeof window === "undefined" || !window.matchMedia) return false;
    return window.matchMedia(PHONE_QUERY).matches;
  });

  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mq = window.matchMedia(PHONE_QUERY);
    const onChange = () => setPhone(mq.matches);
    onChange();
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  return phone;
}
