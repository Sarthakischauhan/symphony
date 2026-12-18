import { memo } from "react";
import { ProviderLogo } from "@sarchauhan/chat";
import { Download, GitFork, Layers, PanelRight, Play, Square } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SidebarTrigger } from "@/components/ui/sidebar";
import { ContextMeter } from "./ContextMeter";
import { modelParts, type Catalog } from "./catalog";
import type { ContextGauge, UsageBreakdown } from "./events";
import type { Workspace } from "./frames";

export const Topbar = memo(function Topbar({
  workspace,
  selected,
  title,
  canFork,
  model,
  catalog,
  owned,
  connected,
  locked,
  busy,
  forking,
  artifactsOpen,
  railOpen,
  context,
  usage,
  onFork,
  onStop,
  onToggleArtifacts,
  onToggleRail,
  onExport,
  onResume,
}: {
  workspace: Workspace | null;
  selected: string;
  title: string;
  canFork: boolean;
  model: string;
  catalog: Catalog | null;
  owned: boolean;
  connected: boolean;
  locked: boolean;
  busy: boolean;
  forking: boolean;
  artifactsOpen: boolean;
  railOpen?: boolean;
  context: ContextGauge | null;
  usage: UsageBreakdown | null;
  onFork: () => void;
  onStop: () => void;
  onToggleArtifacts: () => void;
  onToggleRail?: () => void;
  onExport?: () => void;
  onResume: () => void;
}) {
  const shown = modelParts(catalog, model);
  return (
    <header className="topbar">
      <SidebarTrigger aria-label="Open session navigation" />
      <div className="topbar-title">
        <span className="title" title={selected || workspace?.path || undefined}>
          {title}
        </span>
      </div>
      {selected && !(owned && connected) && (
        <span
          className="status-badge"
          data-status={owned ? "waiting" : "history"}
        >
          {owned ? "reconnecting…" : locked ? "read only" : "history"}
        </span>
      )}
      <ContextMeter context={context} usage={usage} />
      {model && (
        <span className="model" title={model}>
          {shown.provider && <ProviderLogo provider={shown.provider} />}
          {shown.name}
        </span>
      )}
      <div className="topbar-actions">
        {canFork && (
          <Button
            variant="ghost"
            size="icon"
            className="size-7 topbar-icon-btn"
            disabled={forking}
            aria-label="Fork session"
            title="Fork session"
            onClick={onFork}
          >
            <GitFork size={14} />
          </Button>
        )}
        {selected && (
          <Button
            variant="ghost"
            size="icon"
            className="size-7 topbar-icon-btn"
            aria-label="Artifacts"
            title="Artifacts"
            aria-pressed={artifactsOpen}
            onClick={onToggleArtifacts}
          >
            <Layers size={14} aria-hidden="true" />
          </Button>
        )}
        {onExport && (
          <Button
            variant="ghost"
            size="icon"
            className="size-7 topbar-icon-btn"
            aria-label="Export session as Markdown"
            title="Export Markdown"
            onClick={onExport}
          >
            <Download size={14} />
          </Button>
        )}
        {owned && busy && (
          <Button
            variant="ghost"
            size="icon"
            className="size-7 topbar-icon-btn topbar-stop-btn"
            aria-label="Stop run"
            title="Stop run"
            onClick={onStop}
          >
            <Square size={13} />
          </Button>
        )}
        {selected && !owned && !locked && (
          <Button
            variant="ghost"
            size="icon"
            className="size-7 topbar-icon-btn"
            aria-label="Resume session"
            title="Resume session"
            onClick={onResume}
          >
            <Play size={14} />
          </Button>
        )}
        {onToggleRail && (
          <Button
            variant="ghost"
            size="icon"
            className="size-7 topbar-icon-btn"
            aria-label={railOpen ? "Hide workspace inspector" : "Show workspace inspector"}
            title="Toggle workspace inspector"
            aria-pressed={railOpen}
            onClick={onToggleRail}
          >
            <PanelRight size={15} />
          </Button>
        )}
      </div>
    </header>
  );
});
