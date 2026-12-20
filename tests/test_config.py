from pathlib import Path

from core.build_info import BuildInfo
from core.config import AppConfig
from core.paths import CONFIG_FILE_NAME, PROJECT_DIR, config_file_path, resource_path


def test_new_config_is_created_with_defaults(tmp_path):
    path = tmp_path / "config.ini"
    config = AppConfig(path)

    assert path.exists()
    assert config.parallel == AppConfig.DEFAULT_PARALLEL
    assert "[Download]" in path.read_text(encoding="utf-8")


def test_settings_survive_a_restart(tmp_path):
    path = tmp_path / "config.ini"
    config = AppConfig(path)
    config.url = "https://www.example.org/photo/index.php"
    config.dest_folder = Path(r"D:\Bilder\Galerie")
    config.parallel = 5
    config.rate_limit_s = 1.5
    config.flaresolverr_url = "http://localhost:8191/v1"
    config.flaresolverr_hybrid = True
    config.save()

    again = AppConfig(path)
    assert again.url == "https://www.example.org/photo/index.php"
    assert again.dest_folder == Path(r"D:\Bilder\Galerie")
    assert (again.parallel, again.rate_limit_s) == (5, 1.5)
    assert again.flaresolverr_url == "http://localhost:8191/v1"
    assert again.flaresolverr_hybrid is True


def test_invalid_values_fall_back_to_defaults(tmp_path):
    path = tmp_path / "config.ini"
    path.write_text("[Download]\nparallel = 99\nrate_limit_s = abc\nverify_ssl = vielleicht\n",
                    encoding="utf-8")
    config = AppConfig(path)

    assert config.parallel == AppConfig.DEFAULT_PARALLEL
    assert config.rate_limit_s == AppConfig.DEFAULT_RATE_LIMIT_S
    assert config.verify_ssl is AppConfig.DEFAULT_VERIFY_SSL


def test_missing_keys_are_added_to_the_file(tmp_path):
    path = tmp_path / "config.ini"
    path.write_text("[Download]\nparallel = 4\n", encoding="utf-8")
    AppConfig(path)

    text = path.read_text(encoding="utf-8")
    assert "parallel = 4" in text
    assert "flaresolverr_url" in text and "[Splash]" in text


def test_paths_from_source():
    assert config_file_path() == PROJECT_DIR / CONFIG_FILE_NAME
    assert resource_path("assets/fotostapel.ico").exists()


def test_window_title():
    with_build = BuildInfo("Gallery Downloader", "v0.47-0-gabc1234", "2026-12-20 21:00:00", "abc1234", "https://x")
    assert with_build.window_title == "Gallery Downloader  v0.47-0-gabc1234  (2026-12-20 21:00:00)"
    assert BuildInfo("Gallery Downloader", "dev", "", "", "").window_title == "Gallery Downloader  dev"
