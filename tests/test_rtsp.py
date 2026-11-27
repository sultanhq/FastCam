import argparse, pathlib, subprocess, tempfile, time, socket, shutil
from PIL import Image, ImageDraw
ROOT=pathlib.Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser();parser.add_argument("--batch",type=int,choices=range(1,9),default=4);parser.add_argument("--packed",action="store_true");parser.add_argument("--resolution",choices=["800x600","1280x720","1600x1200"],default="800x600");args=parser.parse_args()
w,h=map(int,args.resolution.split("x"));strip=w//4
with tempfile.TemporaryDirectory() as d:
    d=pathlib.Path(d); binary=d/'server'; image=d/'frame.jpg'
    # Arrange - run the actual RTSP server with a simulated OV2640 frame.
    fixture=Image.new('RGB',(w,h),'white');draw=ImageDraw.Draw(fixture)
    for i,color in enumerate(['red','green','blue','white']):draw.rectangle((i*strip,0,(i+1)*strip-1,h-1),fill=color)
    # Include a high-entropy strip so even an eight-packet batch spans multiple writes.
    fixture.paste(Image.effect_noise((w,160),60).convert("RGB"),(0,0))
    fixture.save(image,subsampling=2)
    assert image.stat().st_size>8*1400
    subprocess.run(['cc','-DPORT=18554',f'-DCONFIG_FC_RTP_BATCH={args.batch}',f'-DCONFIG_FC_RTP_PACKED={int(args.packed)}','-I'+str(ROOT/'tests/stubs'),'-I'+str(ROOT/'main'),str(ROOT/'tests/host.c'),str(ROOT/'main/rtsp.c'),str(ROOT/'main/jpeg_rtp.c'),str(ROOT/'tests/short_send.c'),'-Wl,--wrap=sendmsg','-Wl,--wrap=send','-o',str(binary)],check=True)
    p=subprocess.Popen([str(binary),str(image)])
    try:
        for i in range(50):
            try:
                with socket.create_connection(('127.0.0.1',18554),timeout=.1):break
            except OSError:time.sleep(.1)
        else:raise RuntimeError('server did not start')
        # Act - connect, negotiate TCP RTSP, and decode real JPEG video using FFmpeg, with forced short writes and EINTR.
        for _ in range(2):
            result=subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-rtsp_transport','tcp','-i','rtsp://127.0.0.1:18554/live','-frames:v','5','-f','framemd5','-'],capture_output=True,text=True,timeout=20,check=True)
            # Assert - five frames decoded at the requested resolution; reconnect succeeds.
            assert f'#dimensions 0: {args.resolution}' in result.stdout,result.stdout
            assert len([l for l in result.stdout.splitlines() if l and not l.startswith('#')])==5,result.stdout
        # Act - decode colour patches from the RTP/JPEG stream.
        rgb=subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-rtsp_transport','tcp','-i','rtsp://127.0.0.1:18554/live','-frames:v','1','-pix_fmt','rgb24','-threads:v','1','-f','rawvideo','-'],capture_output=True,timeout=20,check=True).stdout
        received=Image.frombytes('RGB',(w,h),rgb);expected=Image.open(image).convert('RGB')
        # Assert - neutral white and primary colours match the original JPEG.
        for i in range(4):
            point=(i*strip+strip//2,h//2)
            assert max(abs(a-b) for a,b in zip(received.getpixel(point),expected.getpixel(point)))<=5,(received.getpixel(point),expected.getpixel(point))
        print('RTSP: decoded and reconnected, and colour patches match the source JPEG')
    except subprocess.CalledProcessError as e:
        print(e.stderr);raise
    finally:p.terminate();p.wait(timeout=5)
