// Shared motion: the spring, the hold timer, the pill glide, the frame loop
// and the reduced motion setting. Both interfaces use this module; nothing
// here draws or holds app state.
export { Spring } from "./spring.ts";
export { DRAIN_RATE, HOLD_MS, HoldTimer, type HoldPhase } from "./hold.ts";
export { boxOf, followSelected, placePill, type Box } from "./glide.ts";
export { FrameLoop, type Frame } from "./loop.ts";
export { onReducedMotion, reducedMotion } from "./media.ts";
