// The launch capability arrives in the URL fragment; keep it tab-scoped.
export const token =
  location.hash.slice(1) || sessionStorage.getItem("symphony-token") || "";
if (location.hash) {
  sessionStorage.setItem("symphony-token", token);
  history.replaceState(null, "", location.pathname);
}
// FastAPI's `detail`: a message, or a list of validation errors.
function reason(value: unknown): string | null {
  if (!value || typeof value !== "object" || !("detail" in value)) return null;
  const { detail } = value;
  if (Array.isArray(detail))
    return detail
      .map((item) =>
        item && typeof item === "object" && "msg" in item
          ? String(item.msg)
          : String(item),
      )
      .join("; ");
  return String(detail);
}
export async function api<T>(path: string, data?: object): Promise<T> {
  const r = await fetch("/api/" + path, {
    method: data ? "POST" : "GET",
    headers: {
      "X-Symphony-Token": token,
      ...(data ? { "Content-Type": "application/json" } : {}),
    },
    body: data ? JSON.stringify(data) : undefined,
  });
  // An answer is accepted with 204 and no body.
  const value: unknown = r.status === 204 ? null : await r.json();
  if (!r.ok) throw new Error(reason(value) ?? r.statusText);
  return value as T;
}
export const withToken = (path: string) =>
  `${path}${path.includes("?") ? "&" : "?"}token=${encodeURIComponent(token)}`;
