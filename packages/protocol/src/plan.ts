// Planner vocabulary (plan 2): steps, scopes and routed plans.
// Shared by the kernel planner, the daemon routes and the plan card.

export type StepKind = "research" | "plan" | "build" | "review" | "vision" | "art" | "web" | "email" | "gui" | "chat";

export const STEP_KINDS: readonly StepKind[] = [
  "research",
  "plan",
  "build",
  "review",
  "vision",
  "art",
  "web",
  "email",
  "gui",
  "chat",
];

// Raw numbers for one call or one reservation. Converted per window by the router.
export type Units = { requests: number; tokensIn: number; tokensOut: number; usd: number };

export type GuiScope = {
  apps: string[];
  hostnames: string[];
  actions: Array<"read" | "navigate" | "type" | "click">;
};

export type PlanStep = {
  id: string;
  title: string;
  kind: StepKind;
  dependsOn: string[];
  gui?: GuiScope;
};

export type RoutingPlan = {
  id: string;
  task: string;
  private: boolean;
  origin: "owner" | "untrusted";
  steps: PlanStep[];
};

export type RoutedStep = PlanStep & {
  provider: string;
  model: string;
  reason: string;
  estimate: string;
  reservedUnits: Units;
};

export type RoutedPlan = Omit<RoutingPlan, "steps"> & {
  steps: RoutedStep[];
  droppedVerify?: string;
  state: "proposed" | "approved" | "rejected" | "running" | "done" | "failed";
};
