// Symphony's dark palette: the [colors] of coding_agent/tui/theme.toml, and the
// literal colors the Textual widgets use beside it. One table, so the native
// client draws the same cells the Textual interface does.

type PaletteKey =
  | "background"
  | "foreground"
  | "accent"
  | "muted"
  | "mutedDim"
  | "edge"
  | "comment"
  | "keyword"
  | "typeKeywords"
  | "string"
  | "function"
  | "variable"
  | "number"
  | "operator"
  | "punctuation"
  | "type"
  | "tag"
  | "attribute"
  | "constant"
  | "surface"
  | "overlay"
  | "subtext"
  | "panelEdgeFocus"
  | "diffAdded"
  | "diffRemoved"

// The palette's colors stay changeable: a theme from /theme replaces them.
type Hex = `#${string}`

const colors: Record<PaletteKey, Hex> = {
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
}

// A theme from the server (`/theme`): its colors by the theme.toml names, snake_case.
// Bumped by every palette change, so what was drawn in the old colors is drawn again.
let paletteVersion = 0

function themeVersion() {
  return paletteVersion
}

function applyPalette(palette: Partial<Record<string, string>>) {
  paletteVersion++
  colors.background = (palette.background as Hex | undefined) ?? colors.background
  colors.foreground = (palette.foreground as Hex | undefined) ?? colors.foreground
  colors.accent = (palette.accent as Hex | undefined) ?? colors.accent
  colors.muted = (palette.muted as Hex | undefined) ?? colors.muted
  colors.mutedDim = (palette.muted_dim as Hex | undefined) ?? colors.mutedDim
  colors.edge = (palette.edge as Hex | undefined) ?? colors.edge
  colors.comment = (palette.comment as Hex | undefined) ?? colors.comment
  colors.keyword = (palette.keyword as Hex | undefined) ?? colors.keyword
  colors.typeKeywords = (palette.type_keywords as Hex | undefined) ?? colors.typeKeywords
  colors.string = (palette.string as Hex | undefined) ?? colors.string
  colors.function = (palette.function as Hex | undefined) ?? colors.function
  colors.variable = (palette.variable as Hex | undefined) ?? colors.variable
  colors.number = (palette.number as Hex | undefined) ?? colors.number
  colors.operator = (palette.operator as Hex | undefined) ?? colors.operator
  colors.punctuation = (palette.punctuation as Hex | undefined) ?? colors.punctuation
  colors.type = (palette.type as Hex | undefined) ?? colors.type
  colors.tag = (palette.tag as Hex | undefined) ?? colors.tag
  colors.attribute = (palette.attribute as Hex | undefined) ?? colors.attribute
  colors.constant = (palette.constant as Hex | undefined) ?? colors.constant
  colors.surface = (palette.surface as Hex | undefined) ?? colors.surface
  colors.overlay = (palette.overlay as Hex | undefined) ?? colors.overlay
  colors.subtext = (palette.subtext as Hex | undefined) ?? colors.subtext
  colors.panelEdgeFocus = (palette.panel_edge_focus as Hex | undefined) ?? colors.panelEdgeFocus
  colors.diffAdded = (palette.diff_added as Hex | undefined) ?? colors.diffAdded
  colors.diffRemoved = (palette.diff_removed as Hex | undefined) ?? colors.diffRemoved
}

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

export { applyPalette, APPROVAL_CHOICES, APPROVAL_TOOLS, colors, literal, SHIMMER_COLORS, themeVersion, WORKING_COLORS }
