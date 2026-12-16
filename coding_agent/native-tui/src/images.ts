// Images in the composer, as the Textual composer takes them (coding_agent/tui/images.py): a paste
// that is nothing but image paths (a file dropped on the terminal) attaches each file and puts an
// `[Image N]` marker in the prompt. A run sends the attached images beside the text; the server
// puts each one where its marker is.

import { existsSync, readFileSync, statSync } from "node:fs"
import { homedir } from "node:os"
import { resolve } from "node:path"

const MEDIA_TYPES: Record<string, string> = {
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".gif": "image/gif",
  ".webp": "image/webp",
  ".bmp": "image/bmp",
  ".tif": "image/tiff",
  ".tiff": "image/tiff",
}

// The server takes at most this many images, each under this many bytes.
const MAX_IMAGES = 8
const MAX_BYTES = 20 * 1024 * 1024

type Attachment = {
  marker: string
  filename: string
  mediaType: string
  path: string
  bytes: number
  dataUrl: string
}

function suffixOf(path: string) {
  const dot = path.lastIndexOf(".")
  return dot < 0 ? "" : path.slice(dot).toLowerCase()
}

// One pasted token as an image file, or null: `~` and file:// URLs resolve, the file must exist.
function imagePath(token: string): string | null {
  let raw = token.trim().split("\\ ").join(" ")
  if (!raw || raw.includes("\n") || raw.includes("\r") || raw.length > 1024) {
    return null
  }
  if (raw.startsWith("file://")) {
    try {
      raw = decodeURIComponent(raw.slice("file://".length).replace(/^[^/]*/, ""))
    } catch {
      return null
    }
  }
  if (raw === "~" || raw.startsWith("~/")) {
    raw = homedir() + raw.slice(1)
  }
  if (!(suffixOf(raw) in MEDIA_TYPES)) {
    return null
  }
  const path = resolve(raw)
  try {
    return existsSync(path) && statSync(path).isFile() ? path : null
  } catch {
    return null
  }
}

// A line split as a shell would: quotes group, a backslash keeps a space. Null when a quote is open.
function pathTokens(text: string): string[] | null {
  const tokens: string[] = []
  let current = ""
  let quote = ""
  for (let index = 0; index < text.length; index++) {
    const char = text[index]
    if (quote) {
      if (char === quote) {
        quote = ""
      } else {
        current += char
      }
    } else if (char === "\"" || char === "'") {
      quote = char
    } else if (char === "\\" && text[index + 1] === " ") {
      current += " "
      index++
    } else if (/\s/.test(char)) {
      if (current) {
        tokens.push(current)
        current = ""
      }
    } else {
      current += char
    }
  }
  if (quote) {
    return null
  }
  if (current) {
    tokens.push(current)
  }
  return tokens
}

// The image files a paste is made of, or [] when it is text (anything in it is not an image file).
function droppedImagePaths(text: string): string[] {
  const stripped = text.trim()
  if (!stripped) {
    return []
  }
  const single = imagePath(stripped)
  if (single !== null) {
    return [single]
  }
  const lines = stripped.split(/\r?\n/).map((line) => line.trim()).filter(Boolean)
  if (lines.length > 1) {
    const paths = lines.map(imagePath)
    return paths.every((path) => path !== null) ? (paths as string[]) : []
  }
  const tokens = pathTokens(stripped)
  if (tokens === null || !tokens.length) {
    return []
  }
  const paths = tokens.map(imagePath)
  return paths.every((path) => path !== null) ? (paths as string[]) : []
}

// The file as an attachment the run sends, or a reason it cannot be one.
function attach(path: string, marker: string): Attachment | string {
  const bytes = statSync(path).size
  if (bytes > MAX_BYTES) {
    return `${path} is larger than 20 MiB`
  }
  const filename = path.slice(path.lastIndexOf("/") + 1)
  const mediaType = MEDIA_TYPES[suffixOf(path)] ?? "image/png"
  const data = readFileSync(path).toString("base64")
  return { marker, filename, mediaType, path, bytes, dataUrl: `data:${mediaType};base64,${data}` }
}

export { attach, droppedImagePaths, MAX_IMAGES }
export type { Attachment }
