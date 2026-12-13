from pathlib import Path
import subprocess,json,re
root=Path('index.html')
assert root.exists(), 'Missing Hyperframes film'
html=root.read_text()
scenes=re.findall(r'data-composition-src="(.*?)" data-start="(\d+)" data-duration="(\d+)"',html)
end=0
copy=''
for path,start,duration in scenes:
    assert int(start)==end
    end+=int(duration)
    copy+=Path(path).read_text().lower()
assert end==60
for name in ['ground','telecom','freight','mining','refinery','rare earths','pharma','fiber','semiconductors','satellites','anthropic','claude code','microsoft','azure','durable intelligence','swarm api','websocket','sqlite','python','1,666,066']:
    assert name in copy,name
assert 'chatgpt' not in copy
print('Timeline, businesses, sponsor credits and revenue present')
if __import__('sys').argv[1:]:
    streams=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json','BnL.mp4']))['streams']
    v,=[s for s in streams if s['codec_type']=='video']
    assert (v['width'],v['height'],v['nb_frames'],float(v['duration']))==(1920,1080,'1800',60)
    assert any(s['codec_type']=='audio' and abs(float(s['duration'])-60)<.1 for s in streams)
    print('1080p, 1800 frames, 60 seconds with audio')
