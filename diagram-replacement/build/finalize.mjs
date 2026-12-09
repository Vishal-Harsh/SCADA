import fs from 'node:fs/promises';
import {FileBlob,PresentationFile} from '@oai/artifact-tool';
import {finalizePresentation} from 'file:///C:/Users/visha/.codex/plugins/cache/openai-primary-runtime/presentations/26.1025.11240/skills/presentations/container_tools/artifact_tool_utils.mjs';
const base='D:/intership project/diagram-replacement';
const skill='C:/Users/visha/.codex/plugins/cache/openai-primary-runtime/presentations/26.1025.11240/skills/presentations';
const result=await finalizePresentation({workspaceDir:base,candidatePath:base+'/build/candidate.pptx',finalPath:base+'/output/UPI_Payment_System_Report_Diagrams.pptx',pythonExecutable:'C:/Users/visha/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe',integrityValidatorPath:skill+'/container_tools/inspect_presentation_package_integrity.py',layoutValidatorPath:skill+'/container_tools/inspect_presentation_layout_geometry.py',layoutArgs:['--expected-slide-size-emu','12193588,6858000'],explicitTotalSlideCount:23,verifyArtifactToolImport:true,receiptPath:base+'/build/validation.json'});
console.log(JSON.stringify(result));
const p=await PresentationFile.importPptx(await FileBlob.load(base+'/output/UPI_Payment_System_Report_Diagrams.pptx'));
for(let i=0;i<p.slides.items.length;i++){await fs.writeFile(`final-${i+1}.png`,new Uint8Array(await (await p.export({slide:p.slides.items[i],format:'png',scale:1})).arrayBuffer()));}
console.log('Rendered all slides');

