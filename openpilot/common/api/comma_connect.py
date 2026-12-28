import os

import requests

from openpilot.common.api.base import BaseApi
from openpilot.common.params import Params
from openpilot.sunnypilot.data_controls import connect_enabled

API_HOST = os.getenv('API_HOST', 'https://api.commadotai.com')


class CommaConnectApi(BaseApi):
  def __init__(self, dongle_id):
    super().__init__(dongle_id, API_HOST)
    self.user_agent = "openpilot-"

  def api_get(self, endpoint, method='GET', timeout=None, access_token=None, session=None, json=None, **params):
    if not connect_enabled(Params()):
      raise requests.ConnectionError("comma connect is off in Device settings")
    return super().api_get(endpoint, method, timeout, access_token, session, json, **params)
