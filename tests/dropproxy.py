"""TCP proxy in front of the test server that can cut the line."""
import socket, threading, time
class DropProxy:
    def __init__(s, target=("127.0.0.1",1247)):
        s.target=target; s.up=0; s.cut_at=None; s.mode="ok"; s.pairs=[]; s.lock=threading.Lock()
        s.srv=socket.socket(); s.srv.bind(("127.0.0.1",0)); s.srv.listen(50); s.port=s.srv.getsockname()[1]
        threading.Thread(target=s._accept,daemon=True).start()
    def _accept(s):
        while True:
            c,_=s.srv.accept()
            if s.mode in("down","freeze"): c.close(); continue
            try: t=socket.create_connection(s.target,5)
            except OSError: c.close(); continue
            s.pairs.append((c,t))
            threading.Thread(target=s._pump,args=(c,t,True),daemon=True).start()
            threading.Thread(target=s._pump,args=(t,c,False),daemon=True).start()
    def arm(s, nbytes, mode):      # after nbytes more client->server bytes: "down" (both ends closed), "freeze" (silence)
        s.up=0; s.cut_at=nbytes; s.armed=mode
    def _pump(s,a,b,upstream):
        try:
            while True:
                d=a.recv(65536)
                if not d: break
                if upstream:
                    with s.lock:
                        s.up+=len(d)
                        if s.cut_at and s.up>=s.cut_at:
                            s.cut_at=None; s.mode=s.armed
                            if s.mode=="down": s.kill()
                while s.mode=="freeze": time.sleep(.1)
                b.sendall(d)
        except OSError: pass
        finally:
            for x in(a,b):
                try:x.close()
                except OSError:pass
    def kill(s):
        for p in s.pairs:
            for x in p:
                try: x.shutdown(2)
                except OSError: pass
                try: x.close()
                except OSError: pass
        s.pairs.clear()
    def heal(s): s.kill(); s.mode="ok"; s.cut_at=None
