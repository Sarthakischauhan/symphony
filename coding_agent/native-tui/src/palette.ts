// Symphony's dark palette: the [colors] of coding_agent/tui/theme.toml, and the
// literal colors the Textual widgets use beside it. One table, so the native
// client draws the same cells the Textual interface does.

const colors = {
  background: "#0a0a0a",
  foreground: "#ededed",
  accent: "#a371f7",
  muted: "#737373",
  mutedDim: "#737373",
  edge: "#262626",
  comment: "#737373",
  keyword: "#db6767",
  typeKeywords: "#db6767",
  string: "#799e7c",
  function: "#6374d0",
  variable: "#ededed",
  number: "#d08a61",
  operator: "#6b6b6b",
  punctuation: "#525252",
  type: "#cda059",
  tag: "#5a9a95",
  attribute: "#8ca0cc",
  constant: "#d08a61",
  surface: "#171717",
  overlay: "#262626",
  subtext: "#a3a3a3",
  panelEdgeFocus: "#484f58",
  diffAdded: "#19301d",
  diffRemoved: "#321c20",
} as const

// Colors the widgets set directly rather than through the palette.
const literal = {
  statusText: "#666666",
  churning: "#858585",
  processComplete: "#858585",
  summaryVerb: "#8ab4cf",
  summaryReason: "#a2adb8",
  failed: "#d66b73",
  toolLive: "#d7a84b",
  toolDone: "#72a57a",
  toolTarget: "#9aa7b2",
  toolBody: "#a4a4a4",
  approvalBorder: "#a77f3d",
  approvalTitle: "#e2b85f",
  approvalHeading: "#e8e8e8",
  approvalSize: "#6e6e6e",
  approvalSubject: "#d8d8d8",
  approvalPrefix: "#8a8a8a",
  menuPadding: "#676767",
  menuHint: "#505050",
  questionChoice: "#c5c5c5",
  questionDescription: "#858585",
  questionHeading: "#d7d7d7",
  runSummaryBorder: "#9b7bc3",
  runSummaryText: "#c2b5cf",
  foldShow: "#5f6b75",
  bannerEdge: "#799e7c",
} as const

const WORKING_COLORS: string[] = ["#6f5930", "#94733a", "#bd9145", "#e2b85f", "#f0d58a", "#d7a84b", "#a77f3d"]
const SHIMMER_COLORS = WORKING_COLORS

type ApprovalChoice = { color: string; meaning: string }
type ApprovalTool = { label: string; title: string; prefix: string }

const APPROVAL_CHOICES: Record<string, ApprovalChoice> = {
  "Allow once": { color: "#8fc49a", meaning: "just this call" },
  "Always allow": { color: "#e0b66b", meaning: "stop asking for anything this session" },
  Deny: { color: "#df8b91", meaning: "skip it; the agent is told no" },
}

// Tool name: the card's border label, its title, and the prefix of the subject line.
const APPROVAL_TOOLS: Record<string, ApprovalTool> = {
  bash: { label: "Bash", title: "Run this command?", prefix: "$ " },
  web_search: { label: "Web Search", title: "Search the web?", prefix: "" },
  write_file: { label: "Write", title: "", prefix: "" },
  generate_image: { label: "Image", title: "", prefix: "" },
  patch: { label: "Update", title: "", prefix: "" },
}

export { APPROVAL_CHOICES, APPROVAL_TOOLS, colors, literal, SHIMMER_COLORS, WORKING_COLORS }
