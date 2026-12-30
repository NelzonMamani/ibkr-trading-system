"""One explicit, opt-in offline composition boundary for M2536 host lanes.

This is not a general sandbox: runtime callbacks and configuration roots must be
owned and controlled by the offline caller. No broker, live connection or
production entry point is created, and no generated originals are monkeypatched.
"""
from pathlib import Path
from types import MappingProxyType
import sys
ROOT=Path(__file__).resolve().parent.parent
for p in (ROOT,ROOT/'port'):
    if str(p) not in sys.path:sys.path.insert(0,str(p))
from RossLab.core2536_host.host import OfflineCoreHost, METHODS as CORE_IDS
from RossLab.feed2536_runtime.host import RuntimeSession, P1_METHODS
from RossLab.tool2536_api_host.host import OfflineApiHost, IDS
from RossLab.tool2536_commands.host import Command, CallbackHost
from RossLab.tool2536_config.host import OfflineConfig, METHOD_IDS

class OfflineMigrationHost:
    """One instance of each lane; no execution permission or fallback resolver."""
    def __init__(self,config_root,*,offline=False,execution_allowed=False):
        if offline is not True or execution_allowed is not False:
            raise PermissionError('migration host is offline-only')
        self.core=OfflineCoreHost(offline=True)
        self.runtime=RuntimeSession(offline=True)
        self.api=OfflineApiHost(offline=True)
        self.config=OfflineConfig(config_root,offline=True)
        self.callbacks=CallbackHost(offline=True)
        self._prior_stages=MappingProxyType({**{n:'core' for n in CORE_IDS},**{n:'runtime' for n in P1_METHODS},**{n:'api' for n in IDS.values()},**{n:'configuration' for n in METHOD_IDS.values()}})
        if len(self._prior_stages)!=57:raise ValueError('prior stage identity drift')
    @property
    def execution_allowed(self):return False
    @property
    def integrated_prior_stage_ids(self):return self._prior_stages
    def command(self):return Command(offline=True)
