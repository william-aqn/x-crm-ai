import {gunzipSync} from "node:zlib";
import {z} from "zod";
import {enrichmentProposal,enrichmentToolInput} from "../shared/product-import";

// Transport encoding only. The decoded fields use the same schema and server-side
// target/version checks as a plain proposal, and never approve or write products.
export function decodeEnrichmentPayload(input:z.infer<typeof enrichmentToolInput>) {
  if(input.proposal_gzip_base64===undefined)return enrichmentProposal.parse(input);
  try {
    const encoded=input.proposal_gzip_base64;
    if(input.candidates.length||input.issues?.length||encoded.length>80000||!encoded.length||encoded.length%4||
      !/^[A-Za-z0-9+/]+={0,2}$/.test(encoded))throw Error();
    const bytes=Buffer.from(encoded,"base64");
    if(bytes.toString("base64")!==encoded)throw Error();
    const json=new TextDecoder("utf-8",{fatal:true}).decode(gunzipSync(bytes,{maxOutputLength:4*1024*1024}));
    const proposal=enrichmentProposal.parse(JSON.parse(json));
    if(proposal.revision!==input.revision||proposal.summary!==input.summary)throw Error();
    return proposal;
  } catch {throw Error("invalid_enrichment_payload");}
}
