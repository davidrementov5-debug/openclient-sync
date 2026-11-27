import os, sys, subprocess, tempfile, time, socket, pathlib, urllib.request, urllib.error
root=pathlib.Path(__file__).resolve().parent.parent
key='local-test-only-key-1234567890'
with socket.socket() as s:
    s.bind(('127.0.0.1',0)); port=s.getsockname()[1]
url=f'http://127.0.0.1:{port}'
with tempfile.TemporaryDirectory() as out:
    shared=root/'companion-source/ports/shared/src/main/java/com/openclient/shared'
    subprocess.run(['javac','--release','8','-d',out,str(shared/'CosmeticWire.java'),str(shared/'ExternalSocial.java'),str(shared/'LanVisualSync.java'),str(root/'tests/ExternalSocialTest.java'),str(root/'tests/InternetPeerProcessTest.java')],check=True)
    process=subprocess.Popen([sys.executable,str(root/'standalone-sync/server.py')],env=dict(os.environ,OC_SYNC_KEY=key,OC_BIND='127.0.0.1',PORT=str(port)))
    try:
        for _ in range(50):
            try:
                with urllib.request.urlopen(url+'/health',timeout=1) as r: assert r.status==200
                break
            except OSError: time.sleep(.1)
        else: raise RuntimeError('relay did not start')
        try: urllib.request.urlopen(urllib.request.Request(url+'/v1/sync',data=b'bad'),timeout=2)
        except urllib.error.HTTPError as e: assert e.code==401
        else: raise AssertionError('missing key accepted')
        subprocess.run(['java','-cp',out,'com.openclient.shared.ExternalSocialTest',url,key],check=True,timeout=25)
        print('PASS unauthenticated requests rejected')
        import uuid
        a,b=str(uuid.uuid4()),str(uuid.uuid4())
        env=dict(os.environ,OPENCLIENT_SYNC_KEY=key)
        cmd=['java','-cp',out,'com.openclient.shared.InternetPeerProcessTest',url]
        peers=[subprocess.Popen(cmd+[a,b,'true'],env=env),subprocess.Popen(cmd+[b,a,'false'],env=env)]
        try:
            for peer in peers: assert peer.wait(timeout=20)==0
        finally:
            for peer in peers:
                if peer.poll() is None: peer.kill(); peer.wait()
    finally:
        process.terminate();process.wait(timeout=5)
