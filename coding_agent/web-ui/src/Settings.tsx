import { useCallback, useEffect, useState } from "react";
import { ProviderLogo } from "@sarchauhan/chat";
import {
  Activity,
  KeyRound,
  Keyboard,
  Monitor,
  Moon,
  Palette,
  RefreshCw,
  Settings,
  ShieldCheck,
  SlidersHorizontal,
  Sun,
} from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { SidebarMenuButton } from "@/components/ui/sidebar";
import { Switch } from "@/components/ui/switch";
import { api } from "./api";
import type { ContextGauge, UsageBreakdown } from "./events";
import type { Workspace } from "./frames";

type QuotaWindowItem = {
  label: string;
  used_percent: number;
  unit: string;
  resets_at: string | null;
  reached: boolean | null;
};

type ProviderUsageItem = {
  provider: string;
  label: string;
  auth_mode: "oauth" | "api_key" | "none";
  oauth_connected: boolean;
  api_key_configured: boolean;
  plan: string;
  email: string;
  message: string;
  windows: QuotaWindowItem[];
  fetched_at: string | null;
};

function formatReset(iso: string | null) {
  if (!iso) return "";
  const ms = Date.parse(iso) - Date.now();
  if (Number.isNaN(ms) || ms <= 0) return "Resets soon";
  const mins = Math.round(ms / 60000);
  if (mins < 60) return `Resets in ${mins}m`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `Resets in ${hours}h ${mins % 60}m`;
  const days = Math.floor(hours / 24);
  return `Resets in ${days}d ${hours % 24}h`;
}

export type ThemeChoice = "system" | "light" | "dark" | "warm";
export type Preferences = {
  showUsage: boolean;
  theme?: ThemeChoice;
};

type SettingsTab = "general" | "appearance" | "usage" | "shortcuts";

type Props = {
  workspace?: Workspace | null;
  defaultModel?: string;
  activeModel?: string;
  context?: ContextGauge | null;
  usage?: UsageBreakdown | null;
  sessionCount?: number;
  messageCount?: number;
  preferences: Preferences;
  onPreferencesChange: (preferences: Preferences) => void;
  pinned: number;
  onClearPins: () => void;
};

const mac = /Mac|iPhone|iPad/.test(navigator.platform);

const THEMES: { id: ThemeChoice; label: string; description: string; icon: typeof Sun }[] = [
  { id: "system", label: "System", description: "Follow OS appearance", icon: Monitor },
  { id: "light", label: "Light", description: "Clean studio light", icon: Sun },
  { id: "dark", label: "Dark", description: "Obsidian dark mode", icon: Moon },
  { id: "warm", label: "Warm", description: "Editorial warm canvas", icon: Palette },
];

export function SettingsDialog({
  workspace,
  defaultModel,
  activeModel,
  preferences,
  onPreferencesChange,
  pinned,
  onClearPins,
}: Props) {
  const [tab, setTab] = useState<SettingsTab>("general");
  const [providerUsage, setProviderUsage] = useState<ProviderUsageItem[] | null>(null);
  const [usageLoading, setUsageLoading] = useState(false);
  const [usageError, setUsageError] = useState("");
  const currentTheme: ThemeChoice = preferences.theme ?? "system";

  const loadProviderUsage = useCallback((refresh = false) => {
    setUsageLoading(true);
    setUsageError("");
    api<{ providers: ProviderUsageItem[] }>(
      `providers/usage${refresh ? "?refresh=true" : ""}`,
    )
      .then((res) => {
        setProviderUsage(Array.isArray(res?.providers) ? res.providers : []);
      })
      .catch((err: unknown) => setUsageError(String(err)))
      .finally(() => setUsageLoading(false));
  }, []);

  useEffect(() => {
    if (tab === "usage" && providerUsage === null && !usageLoading) {
      loadProviderUsage(false);
    }
  }, [tab, providerUsage, usageLoading, loadProviderUsage]);

  const tabs: { id: SettingsTab; label: string; icon: typeof Settings }[] = [
    { id: "general", label: "Configuration", icon: SlidersHorizontal },
    { id: "appearance", label: "Themes", icon: Palette },
    { id: "usage", label: "Usage", icon: Activity },
    { id: "shortcuts", label: "Shortcuts", icon: Keyboard },
  ];

  return (
    <Dialog>
      <DialogTrigger asChild>
        <SidebarMenuButton title={workspace?.path}>
          <Settings />
          <span>Settings</span>
          {workspace && (
            <span className="settings-trigger-meta">{workspace.name}</span>
          )}
        </SidebarMenuButton>
      </DialogTrigger>
      <DialogContent className="settings settings-modal sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Settings</DialogTitle>
          <DialogDescription>
            Configuration, usage, themes, and shortcuts saved in this browser.
          </DialogDescription>
        </DialogHeader>

        <div className="settings-layout">
          <nav className="settings-tabs" aria-label="Settings sections">
            {tabs.map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                type="button"
                className="settings-tab"
                data-active={tab === id || undefined}
                onClick={() => setTab(id)}
              >
                <Icon size={14} aria-hidden="true" />
                <span>{label}</span>
              </button>
            ))}
          </nav>

          <div className="settings-panel">
            {tab === "general" && (
              <>
                <section aria-labelledby="settings-workspace">
                  <h3 id="settings-workspace">Workspace</h3>
                  <dl>
                    <div>
                      <dt>Folder</dt>
                      <dd title={workspace?.path}>{workspace?.display || "—"}</dd>
                    </div>
                    <div>
                      <dt>Branch</dt>
                      <dd>{workspace?.branch || "—"}</dd>
                    </div>
                    <div>
                      <dt>Default model</dt>
                      <dd>{defaultModel || "—"}</dd>
                    </div>
                    {activeModel && (
                      <div>
                        <dt>Active model</dt>
                        <dd>{activeModel}</dd>
                      </div>
                    )}
                  </dl>
                </section>

                <section aria-labelledby="settings-display">
                  <h3 id="settings-display">Display</h3>
                  <label className="settings-row">
                    <span>
                      <strong>Show token usage</strong>
                      <small>Token totals under each reply.</small>
                    </span>
                    <Switch
                      checked={preferences.showUsage}
                      onCheckedChange={(showUsage) =>
                        onPreferencesChange({ ...preferences, showUsage })
                      }
                    />
                  </label>
                </section>

                <section aria-labelledby="settings-sessions">
                  <h3 id="settings-sessions">Sessions</h3>
                  <div className="settings-row">
                    <span>
                      <strong>Pinned sessions</strong>
                      <small>
                        {pinned
                          ? `${pinned} pinned in this browser.`
                          : "Nothing pinned yet."}
                      </small>
                    </span>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={!pinned}
                      onClick={onClearPins}
                    >
                      Clear pins
                    </Button>
                  </div>
                </section>
              </>
            )}

            {tab === "appearance" && (
              <section aria-labelledby="settings-themes">
                <h3 id="settings-themes">Theme</h3>
                <div className="settings-theme-grid" role="radiogroup" aria-label="Color theme">
                  {THEMES.map(({ id, label, description, icon: Icon }) => (
                    <button
                      key={id}
                      type="button"
                      role="radio"
                      aria-checked={currentTheme === id}
                      className="settings-theme-card"
                      data-active={currentTheme === id || undefined}
                      onClick={() =>
                        onPreferencesChange({ ...preferences, theme: id })
                      }
                    >
                      <span className="settings-theme-icon" aria-hidden="true">
                        <Icon size={16} />
                      </span>
                      <strong>{label}</strong>
                      <small>{description}</small>
                    </button>
                  ))}
                </div>
              </section>
            )}

            {tab === "usage" && (
              <section aria-labelledby="settings-providers-usage">
                <div className="settings-section-head">
                  <h3 id="settings-providers-usage">Connected Accounts &amp; Provider Usage</h3>
                  <button
                    type="button"
                    className="settings-refresh-btn"
                    disabled={usageLoading}
                    onClick={() => loadProviderUsage(true)}
                  >
                    <RefreshCw size={12} className={usageLoading ? "spin" : undefined} />
                    <span>{usageLoading ? "Refreshing…" : "Refresh"}</span>
                  </button>
                </div>

                {usageError && <p className="settings-error">{usageError}</p>}

                {usageLoading && providerUsage === null && (
                  <p className="settings-muted">Loading connected providers…</p>
                )}

                {providerUsage && providerUsage.length === 0 && (
                  <p className="settings-muted">
                    No providers connected yet. Run <code>symphony login</code> to connect an OAuth account or configure an API key.
                  </p>
                )}

                {providerUsage && providerUsage.length > 0 && (
                  <div className="settings-provider-list">
                    {providerUsage.map((item) => (
                      <div key={item.provider} className="settings-provider-card">
                        <div className="settings-provider-head">
                          <div className="settings-provider-title">
                            <ProviderLogo provider={item.provider} />
                            <strong>{item.label}</strong>
                            {item.plan && (
                              <span className="settings-provider-plan">{item.plan}</span>
                            )}
                          </div>
                          <span
                            className="settings-auth-pill"
                            data-mode={item.auth_mode}
                          >
                            {item.oauth_connected ? (
                              <>
                                <ShieldCheck size={12} aria-hidden="true" />
                                <span>OAuth</span>
                              </>
                            ) : (
                              <>
                                <KeyRound size={12} aria-hidden="true" />
                                <span>API Key</span>
                              </>
                            )}
                          </span>
                        </div>

                        {item.email && (
                          <div className="settings-provider-sub">{item.email}</div>
                        )}

                        {item.windows.length > 0 ? (
                          <div className="settings-quota-list">
                            {item.windows.map((win) => {
                              const isUsd = win.unit === "usd";
                              const clamped = Math.min(100, Math.max(0, Math.round(win.used_percent)));
                              const tone =
                                win.reached || clamped >= 90
                                  ? "critical"
                                  : clamped >= 70
                                    ? "warning"
                                    : "low";
                              return (
                                <div key={win.label} className="settings-quota-row" data-level={tone}>
                                  <div className="settings-quota-top">
                                    <span>{win.label}</span>
                                    <span className="settings-quota-val">
                                      {isUsd
                                        ? `$${win.used_percent.toFixed(2)}`
                                        : `${clamped}% used`}
                                    </span>
                                  </div>
                                  {!isUsd && (
                                    <div className="settings-usage-bar" aria-hidden="true">
                                      <span style={{ width: `${clamped}%` }} />
                                    </div>
                                  )}
                                  {win.resets_at && (
                                    <div className="settings-quota-reset">
                                      {formatReset(win.resets_at)}
                                    </div>
                                  )}
                                </div>
                              );
                            })}
                          </div>
                        ) : item.message ? (
                          <p className="settings-muted">{item.message}</p>
                        ) : null}
                      </div>
                    ))}
                  </div>
                )}
              </section>
            )}

            {tab === "shortcuts" && (
              <section aria-labelledby="settings-shortcuts">
                <h3 id="settings-shortcuts">Keyboard Shortcuts</h3>
                <div className="settings-row">
                  <strong>Search threads</strong>
                  <kbd>{mac ? "⌘ K" : "Ctrl K"}</kbd>
                </div>
                <div className="settings-row">
                  <strong>Toggle sidebar</strong>
                  <kbd>{mac ? "⌘ B" : "Ctrl B"}</kbd>
                </div>
                <div className="settings-row">
                  <strong>Close modal or palette</strong>
                  <kbd>Esc</kbd>
                </div>
              </section>
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
