import type { Route, Segment } from "../../api/types";
import { ImportProgress } from "../ImportProgress";

export function HeroUploadBar({ route, segments, unavailable }: { route: Route; segments: Segment[]; unavailable?: boolean }) {
  return <ImportProgress route={route} segments={segments} unavailable={unavailable} dark />;
}
