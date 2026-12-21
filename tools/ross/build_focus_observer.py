"""Build a separate V5 stream study from the exact extracted V5 package. No TWS launch."""
import hashlib
from pathlib import Path
import sys
import zipfile

BASE = "1965e3a7bfb5ed4813805e8c6accdb98d9eb4244b16c3becd491e3c83903e21a"
LAUNCHER = "779dfe83530d19f45385f9db8c02b0249f5d7344886f4061470e5eee9de66707"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def build(source, output):
    original = (source / "Ross_Observer_v5.py").read_bytes()
    shell = (source / "Start_Ross_Observer_v5.ps1").read_bytes()
    if digest(original) != BASE or digest(shell) != LAUNCHER:
        raise ValueError("unexpected V5 package")
    code = original.decode()
    import ast
    deps = ast.literal_eval(code.split("DEPS=", 1)[1].splitlines()[0])
    payload = {name: (source / name).read_bytes() for name in deps}
    if any(digest(data) != deps[k] for k, data in payload.items()):
        raise ValueError("unexpected V5 dependency")
    output.mkdir(exist_ok=False)
    for name, data in payload.items():
        dest = output / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    # Keep V5's legacy replay and its self-test intact. The stream worker
    # loads a separate copy with the current chart and trigger implementation.
    root = Path(__file__).resolve().parents[2]
    prefix = "src/strategies/ross_momentum/"
    updated = [prefix + name + ".py" for name in (
        "observation_stream", "observation_feed", "observation_replay",
        "observation_management", "observation_selection", "sim_family_triggers", "three_engine_replay")]
    updated.append("src/strategies/common/triggers/trigger_abcd_continuation.py")
    bundle = output / "FocusBars.zip"
    with zipfile.ZipFile(output / "RossReplay.pyz") as old, zipfile.ZipFile(bundle, "x", zipfile.ZIP_DEFLATED) as new:
        for name in old.namelist():
            if name.startswith("src/") and name not in updated:
                new.writestr(name, old.read(name))
        for name in updated:
            new.write(root / name, name)
    deps[bundle.name] = digest(bundle.read_bytes())

    def replace(old, new):
        nonlocal code
        if code.count(old) != 1:
            raise ValueError("V5 source mismatch " + old)
        code = code.replace(old, new)

    replace("def replay(data=None):", "DEPS=" + repr(deps) + "\nFOCUS_STARTS=deque()\ndef replay(data=None):")
    replace("    replay()\n    if args.self_test:", """    replay()
    sys.path.insert(0, str(Path(__file__).resolve().parent/'FocusBars.zip'))
    # Only suppress the registry's verbose pattern traces from this worker.
    class Console:
        def write(self, value):
            if threading.current_thread().name.startswith("RossChart_"):
                return len(value)
            return sys.__stdout__.write(value)
        def __getattr__(self,name):
            return getattr(sys.__stdout__,name)
    sys.stdout=Console()
    global FocusBars
    from src.strategies.ross_momentum.observation_feed import FocusBars
    if args.self_test:""")
    replace("        def managedAccounts(self,accountsList):", """        def realtimeBar(self,reqId,time,open_,high,low,close,volume,wap,count):
            self.focus.bar(reqId,time,open_,high,low,close,volume,stamp())
        def managedAccounts(self,accountsList):""")
    replace("            with self.lock:\n                if reqId in self.pin_matches:",
            "            self.focus.error(reqId,code)\n            with self.lock:\n                if reqId in self.pin_matches:")
    replace("    segment=reader=display=None", "    api.focus=FocusBars(api,FOCUS_STARTS)\n    segment=reader=display=None")
    replace("                    api.advance_context(", "                    api.focus.step(group,t)\n                    api.advance_context(")
    replace("        self.scans=(self.base/", """        self.focus_file=(self.base/'focus_bars.jsonl').open('x',encoding='utf-8')
        self.meta['stream_study']='V5_FOCUS_TRADES_5S'
        self.scans=(self.base/""")
    replace("    def tick(self,at,rows,api):", """    def flush_focus(self,api):
        for event in api.focus.drain():
            self.focus_file.write(encode(event)+chr(10))
        self.focus_file.flush()
    def tick(self,at,rows,api):
        api.focus.quotes(rows,at)
        self.flush_focus(api)""")
    replace("    def seal(self,api,reason,pool):", """    def seal(self,api,reason,pool):
        self.flush_focus(api)
        self.focus_file.close()""")
    replace("        for name in ('seconds.csv','heartbeat.csv'", "        for name in ('focus_bars.jsonl','seconds.csv','heartbeat.csv'")
    replace("            if display: display.close()", "            api.focus.close()\n            if display: display.close()")
    replace("    print('V5 READ ONLY.", "    print('V5 FOCUS STUDY READ ONLY.")
    compile(code, "Ross_Observer_focus.py", "exec")
    data = code.encode()
    (output / "Ross_Observer_focus.py").write_bytes(data)
    launcher = shell.replace(BASE.upper().encode(), digest(data).upper().encode())
    if launcher == shell:
        raise ValueError("missing launcher digest")
    (output / "Start_Ross_Observer_focus.ps1").write_bytes(
        launcher.replace(b"Ross_Observer_v5.py", b"Ross_Observer_focus.py")
        .replace(b"Stop older observers first.", b"Use only after the existing observer finishes."))


if __name__ == "__main__":
    build(Path(sys.argv[1]), Path(sys.argv[2]))
