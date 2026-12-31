import json
from pathlib import Path
import xml.etree.ElementTree as ET
import cv2
import numpy as np
from realtime.report import summarize
from realtime.pose import Pose, pose_ok
from realtime.config import Config

root = Path(__file__).resolve().parents[1]
manifest = json.loads((root / 'output/live/live_demo_20261113/manifest.json').read_text(encoding='utf-8'))
assert len(manifest['items']) == 100
for item in manifest['items']:
    assert item['complete'] and item['rev'] == 1
    assert item['prior_latency_s'] <= 2
    image = cv2.imdecode(np.fromfile(root / item['png'].lstrip('/'), np.uint8), cv2.IMREAD_UNCHANGED)
    assert image.shape[2] == 4 and list(image.shape[1::-1]) == item['tile_size']
    assert max(image.shape[:2]) <= 1536
    ET.parse(root / item['kml'].lstrip('/'))
    prior, current = item['pose_prior'], item['pose']
    p = Pose(prior['C'], prior['R_wc'], prior['C'][2] - item['ground_alt_enu'])
    assert pose_ok(p, np.asarray(current['C']), np.asarray(current['R_wc']), Config())
summary = summarize(manifest)
summary['all_png_kml_and_pose_gates_valid'] = True
(root / 'docs/acceptance100_summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
for session in ['akaze10']:
    data = json.loads((root / 'output/live' / session / 'manifest.json').read_text(encoding='utf-8'))
    (root / 'docs' / (session + '_summary.json')).write_text(json.dumps(summarize(data), indent=2), encoding='utf-8')
print('PASS: 100 complete records, PNG/KML dimensions, pose gates, all prior publications <= 2s')
