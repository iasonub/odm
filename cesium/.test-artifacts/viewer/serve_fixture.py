import json
from pathlib import Path
import shutil
import struct
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from realtime.state import State
from realtime.server import make_server

fixture = Path(__file__).parent
sample = next(Path(r'D:\yancheng_compressed\wz_flight2').glob('*.JPG'))
shutil.copyfile(str(sample), str(fixture / 'sample.JPG'))
with sample.open('rb') as stream:
    stream.read(2)
    while True:
        marker = stream.read(2)
        length = struct.unpack('>H', stream.read(2))[0]
        if marker[1] in (0xc0, 0xc1, 0xc2):
            _, height, width = struct.unpack('>BHH', stream.read(5))
            break
        stream.seek(length - 2, 1)

state = State('viewer-fixture-' + str(int(time.time())), fixture / str(int(time.time())))
for index in range(100):
    state.publish(dict(id='photo' + str(index+1), status='prior', rev=0,
                       png='/.test-artifacts/viewer/sample.JPG',
                       rect=[120.0,30.0,120.003,30.002], tile_size=[width,height]))

def updates():
    marker = fixture / 'update.json'
    while True:
        if marker.exists():
            try:
                request = json.loads(marker.read_text())
                previous = state.snapshot_since(0)['items'][-1]
                state.publish(dict(previous, rev=request['rev'], status='sfm_window',
                                   png='/.test-artifacts/viewer/sample.JPG?revision=' + str(request['rev'])))
                marker.unlink()
            except Exception as exc:
                print(exc, flush=True)
        time.sleep(0.1)

threading.Thread(target=updates, daemon=True).start()
print(json.dumps(dict(port=8089, width=width, height=height)), flush=True)
make_server(ROOT, state, 8089).serve_forever()
