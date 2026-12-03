import { ProviderLogo } from "@sarchauhan/chat";
import { Folder, GitBranch, Layers } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SidebarTrigger } from "@/components/ui/sidebar";
import { ContextMeter } from "./ContextMeter";
import { modelParts, type Catalog } from "./catalog";
import type { State } from "./events";
import type { Workspace } from "./frames";
import type { Session } from "./Sidebar";

export function Topbar({
  workspace,
  selected,
  session,
  state,
  catalog,
  owned,
  connected,
  locked,
  forking,
  artifactsOpen,
  onFork,
  onStop,
  onToggleArtifacts,
  onResume,
}: {
  workspace: Workspace | null;
  selected: string;
  session: Session | undefined;
  state: State;
  catalog: Catalog | null;
  owned: boolean;
  connected: boolean;
  locked: boolean;
  forking: boolean;
  artifactsOpen: boolean;
  onFork: () => void;
  onStop: () => void;
  onToggleArtifacts: () => void;
  onResume: () => void;
}) {
  const shown = modelParts(catalog, state.model);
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
          {session?.first_message ||
            (selected ? "Untitled session" : "New session")}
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
      <ContextMeter context={state.context} usage={state.usage} />
      {session && (
        <Button variant="outline" size="sm" disabled={forking} onClick={onFork}>
          Fork session
        </Button>
      )}
      {state.model && (
        <span className="model" title={state.model}>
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
      {owned && state.busy && (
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
}
