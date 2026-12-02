// SPDX-License-Identifier: Apache-2.0
import { Box, Eye, Film, ImageIcon, Mic, Monitor, Search, Sparkles, Type, Volume2 } from "lucide-react";

/** The icon of a kind of work on the GPU page (plain view, plan, statistics) —
 *  one map, so a kind looks the same everywhere. */
export const KIND_ICON: Record<string, typeof Film> = {
  video: Film, image: ImageIcon, "3d": Box, pictures: Eye, text: Type, listen: Mic,
  upscale: Film, upscale_image: ImageIcon,
  speak: Volume2, sound: Volume2, other: Sparkles, helper: Search, standby: ImageIcon, screen: Monitor,
};
