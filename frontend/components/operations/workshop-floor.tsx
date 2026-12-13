"use client";

import { memo, useEffect, useRef } from "react";

type Stop = [x: number, y: number, restSeconds: number];
type Route = {
  job: "carry" | "inspect" | "back";
  scale: number;
  speed: number;
  stops: Stop[];
  yellow?: boolean;
};

// The coordinates use the same floor plan as the static sign-in illustration.
const floor: Route[] = [
  {
    job: "carry",
    scale: 0.94,
    speed: 20,
    stops: [
      [565, 105, 1],
      [702, 139, 1.6],
      [747, 90, 0.7],
      [603, 62, 1.2],
    ],
  },
  {
    job: "back",
    scale: 0.72,
    speed: 15,
    stops: [
      [681, 51, 1.2],
      [815, 40, 2],
      [766, 72, 0.4],
    ],
  },
  {
    job: "inspect",
    scale: 1.08,
    speed: 17,
    yellow: true,
    stops: [
      [775, 142, 2.3],
      [871, 168, 0.5],
      [846, 112, 1.5],
    ],
  },
  {
    job: "back",
    scale: 0.87,
    speed: 16,
    stops: [
      [808, 119, 1.7],
      [887, 65, 0.6],
      [965, 100, 2.2],
    ],
  },
  {
    job: "carry",
    scale: 0.76,
    speed: 19,
    stops: [
      [953, 48, 1],
      [872, 37, 0.8],
      [916, 70, 1.3],
    ],
  },
  {
    job: "inspect",
    scale: 0.82,
    speed: 15,
    stops: [
      [620, 202, 1.4],
      [518, 169, 1],
      [549, 215, 2],
      [713, 184, 1.7],
    ],
  },
  {
    job: "back",
    scale: 0.88,
    speed: 16,
    stops: [
      [19, 206, 0.6],
      [23, 82, 2.1],
      [17, 260, 1.3],
    ],
  },
  {
    job: "carry",
    scale: 0.96,
    speed: 19,
    yellow: true,
    stops: [
      [19, 460, 0.5],
      [20, 635, 1.7],
      [16, 338, 2],
    ],
  },
  {
    job: "inspect",
    scale: 0.96,
    speed: 14,
    stops: [
      [1180, 248, 1.8],
      [1178, 124, 1.2],
      [1183, 376, 0.7],
    ],
  },
  {
    job: "carry",
    scale: 1.08,
    speed: 18,
    stops: [
      [1180, 587, 1],
      [1182, 443, 1.9],
      [1177, 676, 0.8],
    ],
  },
  {
    job: "inspect",
    scale: 1.1,
    speed: 16,
    stops: [
      [649, 810, 1.3],
      [437, 793, 1],
      [568, 823, 0.5],
    ],
  },
];

const crew: Route[] = [
  {
    job: "inspect",
    scale: 1,
    speed: 12,
    yellow: true,
    stops: [
      [16, 48, 1],
      [44, 46, 1.7],
      [26, 42, 0.8],
    ],
  },
  {
    job: "back",
    scale: 0.9,
    speed: 11,
    stops: [
      [72, 36, 0.8],
      [96, 47, 2],
      [65, 42, 1.5],
    ],
  },
];

// Bake each walk once. The browser plays it independently of telemetry updates.
function walk(worker: SVGGElement, route: Route) {
  const positions: Keyframe[] = [];
  const facing: Keyframe[] = [];
  const steps: { offset: number; angle: number; lift: number }[] = [];
  let time = 0;
  route.stops.forEach(([x, y, rest], index) => {
    const [toX, toY] = route.stops[(index + 1) % route.stops.length];
    const dx = toX - x;
    const dy = toY - y;
    const distance = Math.hypot(dx, dy);
    const duration = distance / route.speed;
    const cycles = Math.max(1, Math.round(distance / (16 * route.scale)));
    const start = time + rest;
    const transform = `translate(${x}px,${y}px)`;
    positions.push({ offset: time, transform }, { offset: start, transform });
    facing.push({
      offset: time + rest / 2,
      transform: `scaleX(${dx < 0 ? -1 : 1})`,
      easing: "steps(1,end)",
    });
    steps.push({ offset: time, angle: 0, lift: 0 });
    for (let beat = 0; beat < cycles * 4; beat++) {
      steps.push({
        offset: start + (duration * beat) / (cycles * 4),
        angle: [0, 26, 0, -26][beat % 4],
        lift: beat % 2 ? -1.1 : 0,
      });
    }
    time = start + duration;
  });
  positions.push({ ...positions[0], offset: time });
  steps.push({ offset: time, angle: 0, lift: 0 });
  facing.unshift({ ...facing[facing.length - 1], offset: 0 });
  facing.push({ ...facing[0], offset: time });
  const timing = {
    duration: time * 1000,
    iterations: Infinity,
    // Stagger the first stride as well as subsequent stops.
    delay: -(route.stops[0][2] + (route.stops[0][0] % 13) / 13) * 1000,
  };
  const animate = (element: Element, frames: Keyframe[]) =>
    element.animate(
      frames.map((frame) => ({
        ...frame,
        offset: Number(frame.offset) / time,
      })),
      timing,
    );
  const limbs = (sign: number) =>
    steps.map(({ offset, angle }) => ({
      offset,
      transform: `rotate(${sign * angle}deg)`,
    }));
  return [
    animate(worker, positions),
    animate(worker.querySelector(".worker-facing")!, facing),
    animate(worker.querySelector(".worker-left")!, limbs(1)),
    animate(worker.querySelector(".worker-right")!, limbs(-1)),
    animate(
      worker.querySelector(".worker-body")!,
      steps.map(({ offset, lift }) => ({
        offset,
        transform: `translateY(${lift}px)`,
      })),
    ),
  ];
}

export const WorkshopFloor = memo(function WorkshopFloor({
  compact = false,
  paused,
}: {
  compact?: boolean;
  paused: boolean;
}) {
  const scene = useRef<SVGSVGElement>(null);
  const players = useRef<Animation[]>([]);
  const routes = compact ? crew : floor;
  useEffect(() => {
    const svg = scene.current;
    if (!svg) return;
    const animations = Array.from(
      svg.querySelectorAll<SVGGElement>(".worker"),
    ).flatMap((worker, index) => walk(worker, routes[index]));
    players.current = animations;
    return () => animations.forEach((animation) => animation.cancel());
  }, [routes]);
  useEffect(() => {
    const motion = matchMedia("(prefers-reduced-motion: no-preference)");
    const size = matchMedia("(max-width: 810px)");
    function sync() {
      const play =
        !paused &&
        !document.hidden &&
        motion.matches &&
        size.matches === compact;
      for (const animation of players.current) {
        if (play) animation.play();
        else animation.pause();
      }
    }
    sync();
    size.addEventListener("change", sync);
    motion.addEventListener("change", sync);
    document.addEventListener("visibilitychange", sync);
    return () => {
      size.removeEventListener("change", sync);
      motion.removeEventListener("change", sync);
      document.removeEventListener("visibilitychange", sync);
    };
  }, [paused, compact]);
  return (
    <svg
      ref={scene}
      aria-hidden="true"
      focusable="false"
      className={compact ? "workshop-crew" : "workshop-floor"}
      viewBox={compact ? "0 0 112 54" : "0 0 1200 840"}
      preserveAspectRatio={compact ? "xMidYMid meet" : "xMidYMin slice"}
      fill="#fff"
      stroke="#14140f"
      strokeWidth="1.45"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {!compact && (
        <g strokeWidth={1}>
          <use
            href="/workshop-floor.svg#washer"
            transform="translate(593 52) rotate(58)"
          />
          <use
            href="/workshop-floor.svg#washer"
            transform="translate(900 160) rotate(-31) scale(.8)"
          />
          <use
            href="/workshop-floor.svg#washer"
            transform="translate(26 669) rotate(-41)"
          />
          <use
            href="/workshop-floor.svg#washer"
            transform="translate(1171 428) rotate(-45)"
          />
        </g>
      )}
      {routes.map(({ job, stops, scale, yellow }) => (
        <g
          key={stops[0][0]}
          className="worker"
          transform={`translate(${stops[0][0]} ${stops[0][1]})`}
        >
          <g transform={`scale(${scale})`}>
            <use href="/workshop-floor.svg#shadow" stroke="none" />
            <g className="worker-facing">
              <g transform="translate(0 -8)">
                <path className="worker-left" d="M-6-1 -6 6q0 3 6 1l-1-8Z" />
                <path
                  className="worker-right"
                  d="M1-1 2 7q1 2 6 0 1-2-2-3v-5Z"
                />
              </g>
              <use
                className="worker-body"
                fill={yellow ? "#f8e08a" : "#fff"}
                href={`/workshop-floor.svg#${job}-body`}
              />
            </g>
          </g>
        </g>
      ))}
    </svg>
  );
});
