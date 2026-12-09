import fs from 'node:fs/promises';
import {FileBlob, PresentationFile} from '@oai/artifact-tool';
const p=await PresentationFile.importPptx(await FileBlob.load('C:/Users/visha/Downloads/UPI_Payment_System_Final_PPT (2).pptx'));
await fs.writeFile('inspect.ndjson',(await p.inspect({kind:'slide,image',maxChars:200000})).ndjson);
for (const n of [6,8,10,12,14,16,18,20,22]) {const s=p.slides.items[n-1];await fs.writeFile(`before-${n}.png`,new Uint8Array(await (await p.export({slide:s,format:'png',scale:1})).arrayBuffer()));}
console.log('Imported and rendered',p.slides.items.length);
