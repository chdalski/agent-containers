import pytest

from cli import config
from cli.common import Fail


@pytest.fixture
def host_config(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    monkeypatch.setattr(config, "PATH", path)
    return path


def test_no_file_means_defaults(host_config):
    assert config.base_build_args("ubuntu", "26.04") == {}
    assert config.boxes_dir() is None


def test_the_exact_tag_overrides_the_distribution(host_config):
    host_config.write_text(
        '[build.base.ubuntu]\nAPT_MIRROR = "a"\nJOBS = 4\n'
        '[build.base."ubuntu-26.04"]\nAPT_MIRROR = "b"\n'
    )
    assert config.base_build_args("ubuntu", "26.04") == {"APT_MIRROR": "b", "JOBS": "4"}
    assert config.base_build_args("ubuntu", "24.04") == {"APT_MIRROR": "a", "JOBS": "4"}


@pytest.mark.parametrize(
    "text",
    ['[build.sandbox]\nVERSION = "1"\n', "[build.sandbox]\nX = true\n", "[build\n"],
)
def test_invalid_values_fail(host_config, text):
    host_config.write_text(text)
    with pytest.raises(Fail):
        config.sandbox_build_args()


def test_boxes_dir_expands_home(host_config):
    host_config.write_text('[boxes]\ndir = "~/boxes"\n')
    assert config.boxes_dir().is_absolute()
