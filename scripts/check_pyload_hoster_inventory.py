"""Report actual pinned pyLoad hoster plugin inventory, without contacting providers."""
from __future__ import annotations

import ast
from importlib.metadata import distribution
import json
import re
import socket


# Names from upstream's downloader plugin inventory, not a Core routing allowlist.
HOSTERS = {
    "RapidgatorNet": "Rapidgator",
    "NitroflareCom": "Nitroflare",
    "OneFichierCom": "1fichier",
    "TurbobitNet": "Turbobit",
    "MegaCoNz": "Mega",
    "UploadedTo": "Uploaded (legacy)",
}


# Synthetic identifiers only: these URLs are never fetched.
URL_FIXTURES = {
    "RapidgatorNet": "https://rapidgator.net/file/0123456789abcdef",
    "NitroflareCom": "https://nitroflare.com/view/0123456789ABCDEF",
    "OneFichierCom": "https://1fichier.com/?abcdef012345",
    "TurbobitNet": "https://turbobit.net/abcdef012345.html",
    "MegaCoNz": "https://mega.nz/file/AbCd1234#abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG",
    "UploadedTo": "https://uploaded.to/file/abcdef12",
}


def declared_string(cls, name):
    matches = [
        node.value for node in cls.body if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
    ]
    if len(matches) != 1 or not isinstance(matches[0], ast.Constant):
        raise ValueError(f"{cls.name}: missing literal {name}")
    value = matches[0].value
    if not isinstance(value, str) or not value:
        raise ValueError(f"{cls.name}: invalid {name}")
    return value


def main():
    assert {name for _, name in socket.if_nameindex()} == {"lo"}
    package = distribution("pyload-ng")
    assert package.version == "0.5.0b3.dev102"
    files = list(package.files or ())
    assert files, "Installed wheel file inventory unavailable"
    report = []
    patterns = {}
    for plugin, provider in HOSTERS.items():
        relative = f"pyload/plugins/downloaders/{plugin}.py"
        matches = [path for path in files if path.as_posix() == relative]
        assert len(matches) <= 1, "Ambiguous installed plugin"
        row = {"provider": provider, "plugin": plugin, "packaged": bool(matches)}
        if matches:
            source = package.locate_file(matches[0]).read_text(encoding="utf-8")
            tree = ast.parse(source, filename=relative)
            classes = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == plugin]
            assert len(classes) == 1, f"Missing plugin class: {plugin}"
            cls = classes[0]
            assert declared_string(cls, "__type__") == "downloader"
            row["declared_version"] = declared_string(cls, "__version__")
            row["declared_maturity"] = declared_string(cls, "__status__")
            patterns[plugin] = re.compile(declared_string(cls, "__pattern__"))
        report.append(row)
    # Evaluate the installed declarations, not a copied routing regex.
    # This proves representative pattern matching, not live provider behavior
    # or the full pyLoad plugin manager's priority/selection logic.
    for row in report:
        plugin = row["plugin"]
        if not row["packaged"]:
            row["offline_url_pattern"] = "not_tested_missing_plugin"
            continue
        fixture = URL_FIXTURES[plugin]
        matched = sorted(name for name, pattern in patterns.items() if pattern.match(fixture))
        assert matched == [plugin], f"Unexpected representative URL pattern match: {plugin}: {matched}"
        assert not patterns[plugin].match("https://example.invalid/file/abcdef"), plugin
        row["offline_url_pattern"] = "matched_expected_representative_plugin"
    print(json.dumps({"candidate_version": package.version, "hosters": report,
                      "external_provider_tested": False, "public_admission_tested": False,
                      "full_plugin_manager_selection_tested": False},
                     sort_keys=True), flush=True)
    # This is an inventory acceptance, not proof of working provider routes.
    # A missing plugin stays explicitly unverified rather than silently promoted.
    required = set(HOSTERS) - {"UploadedTo"}
    missing = required - {row["plugin"] for row in report if row["packaged"]}
    assert not missing, f"Required pinned candidate plugins missing: {sorted(missing)}"
    print("PINNED_PYLOAD_HOSTER_INVENTORY=PASS", flush=True)


def verify_runtime_selection():
    """Run upstream's actual index and selection, without starting downloads."""
    import logging
    import tempfile
    from types import SimpleNamespace
    from pyload.core.managers.plugin_manager import PluginManager

    # Only persistence/logging collaborators are inert. Plugin discovery,
    # priority, last-match optimization and module loading are upstream code.
    with tempfile.TemporaryDirectory() as profile:
        config = SimpleNamespace(plugin={}, pluginpath=profile,
                                 save_config=lambda *args: None,
                                 add_plugin_config=lambda *args: None,
                                 delete_config=lambda *args: None)
        core = SimpleNamespace(userdir=profile, config=config, debug=0,
                               log=logging.getLogger("pyload-selection"),
                               _=lambda message: message)
        manager = PluginManager(core)
        core.plugin_manager = manager
        expected = [(url, name) for name, url in URL_FIXTURES.items()
                    if name != "UploadedTo"]
        unknown = ("https://example.invalid/file/abcdef", "DefaultPlugin")
        # Test both fresh and cached matching in mixed/repeated batches.
        for batch in (expected, list(reversed(expected)), expected + expected,
                      [unknown, *expected, unknown]):
            actual = manager.parse_urls([url for url, _ in batch])
            assert actual == batch, {"expected_plugins": [n for _, n in batch],
                                     "actual_plugins": [n for _, n in actual]}
        for _, name in expected:
            metadata, kind = manager.find_plugin(name)
            assert kind == "downloader" and metadata["user"] is False, name
            cls = manager.load_class(kind, name)
            assert cls is not None and cls.__name__ == name, name
        print(json.dumps({"runtime_selected": [name for _, name in expected],
                          "unknown_selection": unknown[1],
                          "legacy_uploaded_indexed": "UploadedTo" in manager.downloader_plugins,
                          "external_provider_tested": False}, sort_keys=True), flush=True)
        print("PINNED_PYLOAD_PLUGIN_MANAGER_SELECTION=PASS", flush=True)


if __name__ == "__main__":
    main()
    verify_runtime_selection()
