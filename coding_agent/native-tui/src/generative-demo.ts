// A standalone, local experiment inspired by bypane's Rollout Tuner.
import { matchesShortcut, runApp, text } from "tui"
import { adjustSlider, drawSlider, type SliderSpec } from "./generative.ts"

const controls: SliderSpec[] = [
  { label: "Replicas", min: 1, max: 20, step: 1, value: 3 },
  { label: "Canary traffic", min: 0, max: 100, step: 5, value: 20, unit: "%" },
]
let selected = 0
let submitted = false

const app = runApp({
  view(frame) {
    const width = Math.max(0, Math.min(frame.rect.columns - 4, 52))
    const clip = { x: 2, y: 1, columns: width, rows: Math.max(0, frame.rect.rows - 1) }
    text(frame, 2, 1, "ROLLOUT TUNER  /  generative UI experiment", { fg: "#7aa2ff", bold: true }, clip)
    text(frame, 2, 3, "Adjust the proposed rollout", { fg: "#ededed", bold: true }, clip)
    controls.forEach((control, index) => drawSlider(frame, 2, 5 + index * 2, width, control, selected === index))
    text(frame, 2, 10, `Estimated replicas: ${controls[0].value}  ·  Canary: ${controls[1].value}%`, { fg: "#a1a1a1" }, clip)
    text(frame, 2, 12, submitted ? "Applied locally · edit further or quit" : "↑/↓ select  ·  ←/→ adjust  ·  Enter apply  ·  q quit", { fg: "#a1a1a1" }, clip)
    if (submitted) {
      text(frame, 2, 14, `State: replicas=${controls[0].value}, canaryPct=${controls[1].value}`, { fg: "#62c073" }, clip)
    }
  },
  keys(key) {
    if (matchesShortcut(key, "q") || matchesShortcut(key, "ctrl+c")) { app.stop(); process.exit(0) }
    if (matchesShortcut(key, "up")) selected = (selected + controls.length - 1) % controls.length
    else if (matchesShortcut(key, "down")) selected = (selected + 1) % controls.length
    else if (matchesShortcut(key, "left")) { controls[selected] = adjustSlider(controls[selected], -1); submitted = false }
    else if (matchesShortcut(key, "right")) { controls[selected] = adjustSlider(controls[selected], 1); submitted = false }
    else if (matchesShortcut(key, "enter")) submitted = true
    else return false
    return true
  },
})
