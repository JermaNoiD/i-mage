"""S3_PUBLIC_URL: upload to one address (S3_ENDPOINT), publish links for another (the site's own host)."""
import json
import re

import pytest

from i_mage.cli import main
from i_mage.config import Config, ConfigError
from i_mage.site_config import SiteConfig
from test_site import env, read_tree  # noqa: F401


def test_config_validates_public_url(monkeypatch):
    monkeypatch.setenv('S3_PUBLIC_URL', 'https://phototest.test.com/')
    assert Config.from_env().s3_public_url == 'https://phototest.test.com'
    monkeypatch.setenv('S3_PUBLIC_URL', 'phototest.test.com')
    with pytest.raises(ConfigError, match='S3_PUBLIC_URL must look like'):
        Config.from_env()


def test_site_yaml_wins_over_the_env_default(tmp_path):
    assert SiteConfig.load(str(tmp_path), default_base_url='https://phototest.test.com').base_url == 'https://phototest.test.com'
    (tmp_path / 'site.yaml').write_text('base_url: https://photos.example.com\n')
    assert SiteConfig.load(str(tmp_path), default_base_url='https://phototest.test.com').base_url == 'https://photos.example.com'


def test_links_use_the_public_url_not_the_s3_endpoint(env, capsys, monkeypatch):
    monkeypatch.setenv('S3_PUBLIC_URL', 'https://phototest.test.com')
    assert main(['share', 'create', 'clients/smith']) == 0
    out = capsys.readouterr().out
    assert re.search(r'Link: https://phototest\.test\.com/shares/[\w-]+/#k=', out)
    assert main(['build']) == 0
    page = read_tree(env['site'])['portfolio/index.html'].decode()
    assert 'content="https://phototest.test.com/r/' in page  # og:image
    assert 'https://phototest.test.com/portfolio/' in page
