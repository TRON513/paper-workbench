import { cpSync, mkdirSync } from "node:fs";

const source = new URL("../node_modules/pdfjs-dist/", import.meta.url);
const destination = new URL("../public/_pdfjs/", import.meta.url);
mkdirSync(destination, { recursive: true });

for (const name of ["cmaps", "iccs", "standard_fonts", "wasm", "LICENSE"]) {
  cpSync(new URL(name, source), new URL(name, destination), { recursive: true });
}
