#    Copyright 2025 Genesis Corporation.
#
#    All Rights Reserved.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

import pathlib

from click import testing

from exordos import utils
from exordos.cmd import cli


class TestCli:
    def setup_method(self):
        self.runner = testing.CliRunner()

    def test_dumphelp(self):
        result = self.runner.invoke(cli.exordos, ["dumphelp"])
        assert result.exit_code == 0
        docs = (pathlib.Path(utils.PROJECT_PATH) / "docs/cli/exordos.md").read_text()
        assert "Default: `~/.exordos/exordosctl.yaml`" in docs
        assert str(pathlib.Path.home()) not in docs
