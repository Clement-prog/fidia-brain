import io,tempfile,unittest,zipfile,stat,sys,json,base64
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from attachments import Store,AttachmentError

def archive(files):
 stream=io.BytesIO()
 with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as z:
  for name,value in files:z.writestr(name,value)
 return stream.getvalue()

class Imports(unittest.TestCase):
 def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.store=Store(self.tmp.name,'alice')
 def tearDown(self):self.tmp.cleanup()
 def upload(self,data,name):return self.store.upload(io.BytesIO(data),len(data),name)
 def test_zip_tree_text_and_code_never_executed(self):
  data=archive([('project/index.html','<h1>Bonjour</h1><script>window.bad=true</script>'),('project/app.py','raise Exception("not executed")'),('project/assets/style.css','body{color:red}'),('project/node_modules/x.js','ignored')]);m=self.upload(data,'projet.zip')
  self.assertEqual(m['count'],3);self.assertEqual(m['ignored'],1)
  self.assertIn('<h1>',self.store.read(m['id'],'project/index.html')['text']);text,media,c=self.store.context([m['id']]);self.assertEqual(len(c['included']),3);self.assertFalse(media)
 def test_owner_isolation_and_removal(self):
  m=self.upload(b'Bonjour','note.txt')
  with self.assertRaises(AttachmentError):Store(self.tmp.name,'bob').get(m['id'])
  self.store.remove(m['id']);self.assertEqual(self.store.list(),[])
 def test_traversal_absolute_and_secret_rejected_atomically(self):
  for name in ['../bad','/absolute','C:\\bad','.env','keys/private.pem']:
   with self.assertRaises(AttachmentError):self.upload(archive([(name,'bad')]),'bad.zip')
  self.assertEqual(self.store.list(),[]);self.assertEqual(list(self.store.root.iterdir()),[])
 def test_symlink_and_duplicates_rejected(self):
  b=io.BytesIO()
  with zipfile.ZipFile(b,'w') as z:
   i=zipfile.ZipInfo('link');i.create_system=3;i.external_attr=(stat.S_IFLNK|0o777)<<16;z.writestr(i,'/etc/passwd')
  with self.assertRaises(AttachmentError):self.upload(b.getvalue(),'links.zip')
  with self.assertRaises(AttachmentError):self.upload(archive([('A.txt','one'),('a.txt','two')]),'duplicates.zip')
 def test_zip_bomb_and_truncated_upload_rejected(self):
  with self.assertRaises(AttachmentError):self.upload(archive([('bomb.txt','x'*2000000)]),'bomb.zip')
  with self.assertRaises(AttachmentError):self.store.upload(io.BytesIO(b'a'),10,'note.txt')
  self.assertEqual(self.store.list(),[])
 def test_word_excel_and_presentation(self):
  fixtures=[('doc.docx',[('word/document.xml','<w:document xmlns:w="w"><w:p><w:r><w:t>Document exemple</w:t></w:r></w:p></w:document>')],'Document exemple'),('table.xlsx',[('xl/sharedStrings.xml','<sst xmlns="x"><si><t>Recettes</t></si></sst>'),('xl/worksheets/sheet1.xml','<worksheet xmlns="x"><row><c r="A1" t="s"><v>0</v></c><c r="B1"><f>1+2</f><v>3</v></c></row></worksheet>')],'Recettes'),('slides.pptx',[('ppt/slides/slide1.xml','<p xmlns="x"><t>Présentation exemple</t></p>')],'Présentation exemple')]
  for name,files,expected in fixtures:
   m=self.upload(archive(files),name);out=self.store.read(m['id'],name);self.assertIn(expected,out['text'])
 def test_images_pdf_and_unknown_format(self):
  png=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j6WQAAAAASUVORK5CYII=');m=self.upload(png,'image.png');text,parts,c=self.store.context([m['id']]);self.assertEqual(parts[1]['inlineData']['mimeType'],'image/png')
  self.assertEqual(self.store.context([m['id']],visual=False)[1],[])
  m=self.upload(b'%PDF-1.4\nexample','document.pdf');self.assertEqual(m['files'][0]['kind'],'pdf')
  m=self.upload(b'unknown','legacy.doc');self.assertEqual(m['files'][0]['kind'],'stored');self.assertEqual(len(self.store.context([m['id']])[2]['omitted']),1)
 def test_text_truncation_and_document_entities(self):
  m=self.upload(('a'*200010).encode(),'large.txt');self.assertEqual(m['files'][0]['status'],'Texte partiel');self.assertIn('(extrait)',self.store.context([m['id']])[2]['included'][0])
  m=self.upload(archive([('word/document.xml','<!DOCTYPE x [<!ENTITY x "bad">]><x/>')]),'bad.docx');self.assertNotIn('text',self.store.read(m['id'],'bad.docx'))

if __name__=='__main__':unittest.main(verbosity=2)
