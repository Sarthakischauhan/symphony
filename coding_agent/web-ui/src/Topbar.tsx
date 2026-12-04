import { memo } from "react";
import { ProviderLogo } from "@sarchauhan/chat";
import { Folder, GitBranch, Layers } from "lucide-react";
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
  context,
  usage,
  onFork,
  onStop,
  onToggleArtifacts,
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
  context: ContextGauge | null;
  usage: UsageBreakdown | null;
  onFork: () => void;
  onStop: () => void;
  onToggleArtifacts: () => void;
  onResume: () => void;
}) {
  const shown = modelParts(catalog, model);
  return (
    <header className="topbar">
      <SidebarTrigger aria-label="Open session navigation" />
      <div className="topbar-title">
        <span className="topbar-place" title={workspace?.path}>
          {workspace ? (
            <>
              <span>
                <Folder aria-hidden="true" />
                {workspace.name}
              </span>
              {workspace.branch && (
                <span>
                  <GitBranch aria-hidden="true" />
                  {workspace.branch}
                </span>
              )}
            </>
          ) : (
            "symphony"
          )}
        </span>
        <span className="title" title={selected || undefined}>
          {title}
        </span>
      </div>
      {/* A live, connected session shows its context gauge; other
          states keep a short plain-text status. */}
      {selected && !(owned && connected) && (
        <span
          className="status-badge"
          data-status={owned ? "waiting" : "history"}
        >
          {owned ? "reconnecting…" : locked ? "read only" : "history"}
        </span>
      )}
      <ContextMeter context={context} usage={usage} />
      {canFork && (
        <Button variant="outline" size="sm" disabled={forking} onClick={onFork}>
          Fork session
        </Button>
      )}
      {model && (
        <span className="model" title={model}>
          {shown.provider && <ProviderLogo provider={shown.provider} />}
          {shown.name}
        </span>
      )}
      {selected && (
        <Button
          variant="outline"
          size="sm"
          aria-pressed={artifactsOpen}
          onClick={onToggleArtifacts}
        >
          <Layers aria-hidden="true" />
          Artifacts
        </Button>
      )}
      {owned && busy && (
        <Button variant="outline" size="sm" onClick={onStop}>
          Stop run
        </Button>
      )}
      {selected && !owned && !locked && (
        <Button size="sm" onClick={onResume}>
          Resume session
        </Button>
      )}
    </header>
  );
});
