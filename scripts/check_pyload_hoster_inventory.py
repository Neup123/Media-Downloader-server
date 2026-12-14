"""Report actual pinned pyLoad hoster plugin inventory, without contacting providers."""
from __future__ import annotations

import ast
from importlib.metadata import distribution
import json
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
        report.append(row)
    print(json.dumps({"candidate_version": package.version, "hosters": report,
                      "external_provider_tested": False, "public_admission_tested": False},
                     sort_keys=True), flush=True)
    # This is an inventory acceptance, not proof of working provider routes.
    # A missing plugin stays explicitly unverified rather than silently promoted.
    assert any(row["packaged"] for row in report), "No representative downloader plugins found"
    print("PINNED_PYLOAD_HOSTER_INVENTORY=PASS", flush=True)


if __name__ == "__main__":
    main()
