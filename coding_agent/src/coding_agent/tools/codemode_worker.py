from __future__ import annotations

import json

import quickjs

_BOOT = """
({code, names}) => {
    const tools = Object.create(null), output = [];
    let calls = [], pending = [], done = false, error = null, size = 0;
    const text = value => {
        const line = typeof value === "string" ? value : JSON.stringify(value);
        size += (line ?? "").length + 1;
        if (size > 128000) throw Error("Code Mode output too large");
        output.push(line);
    };
    for (const name of names) {
        tools[name] = (args = {}) => new Promise((resolve, reject) => {
            calls.push({name, args});
            pending.push({resolve, reject});
        });
    }
    const AsyncFunction = (async () => {}).constructor;
    const script = new AsyncFunction("tools", "text", "console", code);
    script(tools, text, {log: (...args) => args.forEach(text)})
        .then(value => { if (value !== undefined) text(value); })
        .catch(reason => { error = String(reason); })
        .finally(() => { done = true; });
    return replies => {
        if (replies) {
            const batch = pending;
            pending = [];
            calls = [];
            replies.forEach(({ok, value}, i) => {
                if (ok) batch[i].resolve(value);
                else batch[i].reject(Error(value));
            });
            return;
        }
        if (done) return JSON.stringify({output: output.join("\\n"), error});
        if (!calls.length) throw Error("Script stalled on an unresolved promise");
        return JSON.stringify({calls});
    };
}
"""


def main() -> None:
    context = quickjs.Context()
    context.set_memory_limit(64 * 1024 * 1024)
    step = context.eval(_BOOT)(context.parse_json(input()))
    while True:
        while context.execute_pending_job():
            pass
        message = step()
        print(message, flush=True)
        if "calls" not in json.loads(message):
            return
        step(context.parse_json(input()))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps({"error": str(exc) or type(exc).__name__}), flush=True)
