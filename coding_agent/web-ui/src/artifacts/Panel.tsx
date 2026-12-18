import { useEffect, useState } from "react";
import {
  Braces,
  ExternalLink,
  FileImage,
  Globe,
  Maximize2,
  Minimize2,
  Table,
  X,
} from "lucide-react";
import { api } from "../api";
import type { ArtifactKind, ArtifactListing } from "../frames";
import { ArtifactPreview } from "./Preview";

const ICONS: Record<ArtifactKind, typeof Globe> = {
  html: Globe,
  csv: Table,
  json: Braces,
  image: FileImage,
};

function formatBytes(bytes: number) {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${bytes} B`;
}

export function ArtifactsPanel({
  sessionId,
  revision,
  onClose,
}: {
  sessionId: string;
  revision: number;
  onClose: () => void;
}) {
  const [listing, setListing] = useState<ArtifactListing | null>(null);
  const [picked, setPicked] = useState("");
  const [failure, setFailure] = useState("");
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    let live = true;
    api<ArtifactListing>(`sessions/${sessionId}/artifacts`)
      .then((value) => {
        if (!live) return;
        setListing(value);
        setFailure("");
      })
      .catch((e: unknown) => live && setFailure(String(e)));
    return () => {
      live = false;
    };
  }, [sessionId, revision]);

  useEffect(() => {
    if (!expanded) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setExpanded(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [expanded]);

  const artifacts = listing?.artifacts ?? [];
  const shown = artifacts.find((a) => a.id === picked) ?? artifacts.at(-1);
  const ShownIcon = shown ? ICONS[shown.kind] : Globe;

  const content = (
    <aside
      className="artifacts-panel"
      data-expanded={expanded || undefined}
      aria-label="Artifacts"
    >
      <header className="artifacts-head">
        <div className="artifacts-head-title">
          <span>Artifacts</span>
          {artifacts.length > 0 && (
            <span className="artifacts-count">{artifacts.length}</span>
          )}
        </div>
        <div className="artifacts-head-actions">
          {shown && (
            <button
              type="button"
              className="artifacts-icon-btn"
              aria-label={expanded ? "Restore artifacts panel" : "Expand artifacts fullscreen"}
              title={expanded ? "Restore panel" : "Expand fullscreen"}
              onClick={() => setExpanded((v) => !v)}
            >
              {expanded ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
            </button>
          )}
          <button
            type="button"
            className="artifacts-icon-btn"
            aria-label="Close artifacts"
            onClick={() => {
              setExpanded(false);
              onClose();
            }}
          >
            <X size={15} aria-hidden="true" />
          </button>
        </div>
      </header>

      {failure && <p className="artifact-error">{failure}</p>}

      {listing && !artifacts.length && (
        <div className="artifact-empty-state">
          <Globe size={20} aria-hidden="true" />
          <strong>No artifacts yet</strong>
          <p>
            HTML pages, CSV tables, JSON files, and images the agent creates
            appear here for live preview.
          </p>
        </div>
      )}

      {!!artifacts.length && (
        <ul className="artifacts-list">
          {artifacts.map((artifact) => {
            const Icon = ICONS[artifact.kind];
            return (
              <li key={artifact.id}>
                <button
                  type="button"
                  aria-current={artifact.id === shown?.id}
                  onClick={() => setPicked(artifact.id)}
                  title={artifact.source}
                >
                  <Icon size={14} aria-hidden="true" />
                  <span className="artifact-title">{artifact.title}</span>
                  <span className="artifact-meta">
                    v{artifact.version} · {formatBytes(artifact.size)}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}

      {shown && listing && (
        <section
          className="artifact-preview"
          aria-label={`Preview of ${shown.title}`}
        >
          <div className="artifact-preview-bar">
            <div className="artifact-preview-info">
              <ShownIcon size={13} aria-hidden="true" />
              <span className="artifact-preview-name">{shown.title}</span>
              <span className="artifact-kind-pill">
                {shown.kind.toUpperCase()} · v{shown.version}
              </span>
            </div>
            <a
              className="artifact-open"
              href={`${listing.base}/${shown.id}/${shown.entry}`}
              target="_blank"
              rel="noopener noreferrer"
            >
              <span>Open</span>
              <ExternalLink size={12} aria-hidden="true" />
            </a>
          </div>
          <div className="artifact-preview-stage">
            <ArtifactPreview
              key={`${shown.id}:${shown.version}`}
              artifact={shown}
              base={listing.base}
            />
          </div>
        </section>
      )}
    </aside>
  );

  if (expanded) {
    return (
      <div
        className="artifacts-modal-backdrop"
        role="presentation"
        onClick={(e) => {
          if (e.target === e.currentTarget) setExpanded(false);
        }}
      >
        {content}
      </div>
    );
  }

  return content;
}
