import http.server,os,socket,ssl,subprocess,tempfile,threading,unittest
from unittest.mock import patch
import debrid_storage, debrid_transfer
class Server(http.server.ThreadingHTTPServer): daemon_threads=True
class Tests(unittest.TestCase):
 def test_interrupted_real_tls_response_resumes_and_publishes(self):
  with tempfile.TemporaryDirectory() as root:
   cert=os.path.join(root,'cert.pem');key=os.path.join(root,'key.pem')
   subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',key,'-out',cert,'-days','1','-subj','/CN=files.example','-addext','subjectAltName=DNS:files.example'],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
   content=b'abcdefghij';requests=[]
   class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
     requests.append((self.headers.get('Range'),self.headers.get('If-Range')))
     if len(requests)==1:
      self.send_response(200);self.send_header('ETag','"v1"');self.send_header('Content-Length',str(len(content)));self.end_headers()
      self.wfile.write(content[:4]);self.wfile.flush();self.close_connection=True
     else:
      self.send_response(206);self.send_header('ETag','"v1"');self.send_header('Content-Length','6');self.send_header('Content-Range','bytes 4-9/10');self.end_headers();self.wfile.write(content[4:])
   server=Server(('127.0.0.1',0),Handler);context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(cert,key);server.socket=context.wrap_socket(server.socket,server_side=True)
   thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
   class Pinned(debrid_transfer._PinnedHTTPS):
    def __init__(self,host,addresses,timeout):
     super().__init__(host,addresses,timeout);self._context=ssl.create_default_context(cafile=cert)
   def fetch(out,**kw): return debrid_transfer.download('https://files.example/media',out,len(content),**kw)
   addr=[(socket.AF_INET,socket.SOCK_STREAM,6,('127.0.0.1',server.server_port))]
   try:
    with patch.object(debrid_transfer,'_addresses',return_value=addr),patch.object(debrid_transfer,'_PinnedHTTPS',Pinned):
     with self.assertRaises(debrid_transfer.TransferError): debrid_storage.store(root,'a'*40,'movie.mkv',len(content),fetch,resume_key='b'*64)
     path=debrid_storage.store(root,'a'*40,'movie.mkv',len(content),fetch,resume_key='b'*64)
    with open(path,'rb') as f:self.assertEqual(f.read(),content)
    self.assertEqual(requests,[(None,None),('bytes=4-','"v1"')])
   finally: server.shutdown();server.server_close();thread.join(3)
if __name__=='__main__': unittest.main()
