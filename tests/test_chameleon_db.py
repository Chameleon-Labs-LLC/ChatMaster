"""Tests for ChameleonLabs PostgreSQL SSL mode handling."""

import ssl
from unittest.mock import AsyncMock, patch

import pytest

from app.chameleon_db import ChameleonLabsDB, _build_ssl_setting


class TestBuildSslSetting:
    def test_passthrough_modes(self):
        for mode in ('disable', 'allow', 'prefer', 'require'):
            assert _build_ssl_setting(mode) == mode

    def test_verify_ca_validates_cert_without_hostname(self):
        ctx = _build_ssl_setting('verify-ca')
        assert isinstance(ctx, ssl.SSLContext)
        assert ctx.verify_mode == ssl.CERT_REQUIRED
        assert ctx.check_hostname is False

    def test_verify_full_validates_cert_and_hostname(self):
        ctx = _build_ssl_setting('verify-full')
        assert isinstance(ctx, ssl.SSLContext)
        assert ctx.verify_mode == ssl.CERT_REQUIRED
        assert ctx.check_hostname is True

    def test_verify_modes_use_provided_ca_bundle(self):
        with patch('app.chameleon_db.ssl.create_default_context') as create_ctx:
            _build_ssl_setting('verify-full', '/path/to/rds-bundle.pem')
        create_ctx.assert_called_once_with(cafile='/path/to/rds-bundle.pem')

    def test_verify_modes_default_to_system_trust_store(self):
        with patch('app.chameleon_db.ssl.create_default_context') as create_ctx:
            _build_ssl_setting('verify-ca')
        create_ctx.assert_called_once_with(cafile=None)

    def test_unknown_mode_rejected(self):
        with pytest.raises(ValueError):
            _build_ssl_setting('bogus')


class TestConnectSslWiring:
    async def _connect(self, url: str) -> dict:
        db = ChameleonLabsDB(url)
        with patch('asyncpg.create_pool', new=AsyncMock()) as create_pool:
            assert await db.connect() is True
        return create_pool.call_args.kwargs

    async def test_default_mode_is_prefer(self):
        kwargs = await self._connect('postgresql://u:p@db.example.com:5432/app')
        assert kwargs['ssl'] == 'prefer'

    async def test_require_mode_passed_through(self):
        kwargs = await self._connect(
            'postgresql://u:p@db.example.com:5432/app?sslmode=require'
        )
        assert kwargs['ssl'] == 'require'

    async def test_verify_full_gets_verifying_context(self):
        kwargs = await self._connect(
            'postgresql://u:p@db.example.com:5432/app?sslmode=verify-full'
        )
        ctx = kwargs['ssl']
        assert isinstance(ctx, ssl.SSLContext)
        assert ctx.verify_mode == ssl.CERT_REQUIRED
        assert ctx.check_hostname is True

    async def test_verify_ca_gets_verifying_context(self):
        kwargs = await self._connect(
            'postgresql://u:p@db.example.com:5432/app?sslmode=verify-ca'
        )
        ctx = kwargs['ssl']
        assert isinstance(ctx, ssl.SSLContext)
        assert ctx.verify_mode == ssl.CERT_REQUIRED
        assert ctx.check_hostname is False

    async def test_invalid_sslmode_fails_connect(self):
        db = ChameleonLabsDB('postgresql://u:p@db.example.com/app?sslmode=bogus')
        with patch('asyncpg.create_pool', new=AsyncMock()) as create_pool:
            assert await db.connect() is False
        create_pool.assert_not_called()
