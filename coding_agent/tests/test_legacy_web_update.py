"""Old updaters import the new package's bundle module after replacing files."""


def test_legacy_updater_can_finish_after_web_bundle_was_inlined(tmp_path, monkeypatch):
    # This is the post-install sequence in releases that downloaded web assets
    # separately. The new release includes those assets in its wheel instead.
    monkeypatch.setenv("SYMPHONY_HOME", str(tmp_path))
    from coding_agent.web import bundle

    try:
        result = bundle.install("0.0.13", bundle.bundle_root())
    except bundle.BundleError as exc:
        raise AssertionError("legacy updater must finish without downloading assets") from exc
    assert result == bundle.bundle_root()
    assert not list(tmp_path.iterdir())
