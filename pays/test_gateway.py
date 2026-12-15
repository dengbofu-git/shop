from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from pays.service import client


class GatewayTests(SimpleTestCase):
    @override_settings(ALIPAY_PAY_URL='https://openapi-sandbox.dl.alipaydev.com/gateway.do?')
    def test_sandbox_configuration_selects_sandbox_sdk(self):
        with patch('pays.service.AliPay') as provider, patch('builtins.open', unittest_open()):
            client()
        self.assertIs(provider.call_args.kwargs.get('debug'), True)

    @override_settings(ALIPAY_PAY_URL='https://openapi.alipay.com/gateway.do?')
    def test_production_configuration_does_not_select_sandbox(self):
        with patch('pays.service.AliPay') as provider, patch('builtins.open', unittest_open()):
            client()
        self.assertIs(provider.call_args.kwargs.get('debug'), False)


def unittest_open():
    from unittest.mock import mock_open
    return mock_open(read_data='synthetic-public-key')
