"""Offline regression for required pyLoad hoster inventory evidence."""
from pathlib import PurePosixPath
from unittest.mock import patch

import pytest

from scripts import check_pyload_hoster_inventory as inventory


class FakeDistribution:
    version = "0.5.0b3.dev102"

    def __init__(self, missing):
        self.files = [PurePosixPath(f"pyload/plugins/downloaders/{name}.py")
                      for name in inventory.HOSTERS if name not in missing]

    def locate_file(self, path):
        return self

    def read_text(self, encoding):
        raise AssertionError("not used")


@pytest.mark.parametrize("missing", ["RapidgatorNet", "NitroflareCom", "OneFichierCom", "TurbobitNet", "MegaCoNz"])
def test_required_plugin_inventory_cannot_silently_shrink(missing, capsys):
    class SourceDistribution(FakeDistribution):
        def locate_file(self, path):
            name = path.stem
            fixture = inventory.URL_FIXTURES[name]
            import re
            from io import StringIO
            from types import SimpleNamespace
            source = (f"class {name}:\n"
                      f"    __type__ = 'downloader'\n"
                      f"    __version__ = '1'\n"
                      f"    __status__ = 'testing'\n"
                      f"    __pattern__ = {re.escape(fixture)!r}\n")
            return SimpleNamespace(read_text=lambda encoding: source)
    with patch.object(inventory.socket, "if_nameindex", return_value=[(1, "lo")]), patch.object(
        inventory, "distribution", return_value=SourceDistribution({missing, "UploadedTo"})
    ):
        with pytest.raises(AssertionError, match="Required pinned candidate plugins missing"):
            inventory.main()
    assert "PINNED_PYLOAD_HOSTER_INVENTORY=PASS" not in capsys.readouterr().out
