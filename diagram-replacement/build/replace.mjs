import fs from 'node:fs/promises';
import {FileBlob,PresentationFile} from '@oai/artifact-tool';
const p=await PresentationFile.importPptx(await FileBlob.load('C:/Users/visha/Downloads/UPI_Payment_System_Final_PPT (2).pptx'));
const entries=JSON.parse(await fs.readFile('diagrams.json','utf8'));
const inspect=(await p.inspect({kind:'image',maxChars:200000})).ndjson.split('\n').filter(Boolean).map(x=>JSON.parse(x));
for(const e of entries){
 const old=inspect.filter(x=>x.slideIndex===e.slide-1&&x.position.width>400).at(-1);
 const im=p.resolve(old.id); const bytes=await fs.readFile(e.path);
 im.replace({blob:bytes,contentType:e.path.endsWith('.png')?'image/png':'image/jpeg',alt:`${e.name} diagram extracted from report, PDF page ${e.page}`,fit:'contain'});
 // Fit the full diagram between the heading, footer and decorative artwork.
 const box={left:68,top:e.slide===22?158:132,width:940,height:e.slide===22?528:548};
 const scale=Math.min(box.width/e.size[0],box.height/e.size[1]);
 const w=e.size[0]*scale,h=e.size[1]*scale;
 im.frame={left:box.left+(box.width-w)/2,top:box.top+(box.height-h)/2,width:w,height:h};
 im.crop={left:0,top:0,right:0,bottom:0};
}
await (await PresentationFile.exportPptx(p)).save('edited-artifact.pptx');
console.log('Replaced nine diagrams');
