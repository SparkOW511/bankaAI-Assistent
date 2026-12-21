import React from "react";
import { Composition } from "remotion";
import { Demo, FPS, HEIGHT, TIMELINE, WIDTH } from "./Demo";

export const Root: React.FC = () => (
  <Composition
    id="Demo"
    component={Demo}
    durationInFrames={TIMELINE.total}
    fps={FPS}
    width={WIDTH}
    height={HEIGHT}
  />
);
