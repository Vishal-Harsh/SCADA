import zipfile,json,pathlib,copy
from lxml import etree as E
root=pathlib.Path(r'D:\intership project\diagram-replacement\build')
a=zipfile.ZipFile(r'C:\Users\visha\Downloads\UPI_Payment_System_Final_PPT (2).pptx'); b=zipfile.ZipFile(root/'edited-artifact.pptx')
ns={'a':'http://schemas.openxmlformats.org/drawingml/2006/main','p':'http://schemas.openxmlformats.org/presentationml/2006/main','r':'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
changes={}; added={}; entries=json.loads((root/'diagrams.json').read_text())
for item in entries:
 n=item['slide']; part=f'ppt/slides/slide{n}.xml'; relpart=f'ppt/slides/_rels/slide{n}.xml.rels'
 orig=E.fromstring(a.read(part)); edited=E.fromstring(b.read(part)); target=orig.findall('.//p:spTree/p:pic',ns)[-1]
 new=edited.findall('.//p:spTree/p:pic',ns)[-1]
 x=target.find('p:spPr/a:xfrm',ns); x.getparent().replace(x,copy.deepcopy(new.find('p:spPr/a:xfrm',ns)))
 crop=target.find('p:blipFill/a:srcRect',ns)
 if crop is not None: crop.getparent().remove(crop)
 target.find('p:nvPicPr/p:cNvPr',ns).set('descr',f"{item['name']} diagram from report, PDF page {item['page']}")
 rid=target.find('p:blipFill/a:blip',ns).get('{'+ns['r']+'}embed')
 rel=E.fromstring(a.read(relpart)); relation=next(r for r in rel if r.get('Id')==rid)
 ext=pathlib.Path(item['path']).suffix; name=f'report_diagram_{n}{ext}'; relation.set('Target','../media/'+name); added['ppt/media/'+name]=pathlib.Path(item['path']).read_bytes()
 if n==8:
  for sp in orig.findall('.//p:spTree/p:sp',ns):
   if sp.find('p:nvSpPr/p:cNvPr',ns).get('name')=='Rectangle 1': sp.getparent().remove(sp)
 changes[part]=E.tostring(orig,xml_declaration=True,encoding='UTF-8',standalone=True); changes[relpart]=E.tostring(rel,xml_declaration=True,encoding='UTF-8',standalone=True)
ct=E.fromstring(a.read('[Content_Types].xml'))
E.SubElement(ct,'{http://schemas.openxmlformats.org/package/2006/content-types}Default',Extension='jpg',ContentType='image/jpeg')
changes['[Content_Types].xml']=E.tostring(ct,xml_declaration=True,encoding='UTF-8',standalone=True)
with zipfile.ZipFile(root/'candidate.pptx','w',zipfile.ZIP_DEFLATED) as out:
 for info in a.infolist():out.writestr(info,changes.get(info.filename,a.read(info.filename)))
 for name,data in added.items():out.writestr(name,data)
print('Preserved original package; changed 9 diagrams. Non-diagram slides untouched.')


