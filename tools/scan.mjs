// Scans every tracked (or not-ignored) file; exits 1 on any banned pattern.
import { execSync } from "node:child_process";
import { readFileSync } from "node:fs";

const files = execSync("git ls-files -co --exclude-standard", { encoding: "utf8" })
  .split("\n").filter(Boolean)
  .filter((f) => f !== "tools/scan.mjs" && f !== "LICENSE");

const R = String.raw;
const patterns = [
  // infrastructure and vendors
  R`cloudflare`, R`\bR2\b`, R`durable object`, R`wrangler`, R`workers\.dev`, R`vercel`, R`supabase`, R`\bAWS\b`, R`\bS3\b`,
  R`\bhub\b`, R`coordinator`, R`validator`, R`verifier`, R`ledger`, R`drand`, R`libp2p`, R`\bworkers?\b`,
  // internal machines
  R`\bws100\b`, R`\bws1060\b`, R`mrp-gpu`, R`pool180`, R`srv65`, R`linux5`, R`boss-pc`, R`911srv`, R`nanasrv`, R`mini166`,
  R`core-engine`, R`mac-deploy`, R`builder-\d+`, R`gpu-mac`, R`gpu-tester`,
  // addresses, paths, keys
  R`\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b`, R`(?<![A-Za-z0-9])[A-Za-z]:\x5c`, R`/Users/`, R`/home/\w+`,
  R`dmk_[\w-]{20,}`, R`whsec_[\w-]{8,}`, R`sk-\w{16,}`, R`ghp_`, R`AKIA`, R`\b911`,
  // models
  R`hunyuan`, R`tencent`, R`trellis`, R`flux`, R`tripo`, R`meshy`, R`rodin`, R`stable ?diffusion`, R`midjourney`,
  // crypto words
  R`\bcoins?\b`, R`wallet`, R`blockchain`, R`\bmining\b`, R`web3`, R`\bNFT`, R`crypto(?!\.randomUUID)`, R`solana`,
  // money numbers
  R`\d\s*%(?![0-9A-F]{2})`, R`\bpercent`, R`\brate\b`, R`exchange`, R`\busd\b`, R`\$\d`,
  // people
  R`Jensen`, R`Wang`,
].map((p) => [p, new RegExp(p, "i")]);

const email = /[\w.+-]+@[\w-]+(\.[\w-]+)+/g;
let hits = 0;
for (const f of files) {
  readFileSync(f, "utf8").split("\n").forEach((line, i) => {
    for (const [p, re] of patterns) {
      if (re.test(line)) { console.log(`${f}:${i + 1}: [${p}] ${line.trim().slice(0, 110)}`); hits++; }
    }
    for (const m of line.match(email) ?? []) {
      if (m !== "noreply@decenmind.ai") { console.log(`${f}:${i + 1}: [email] ${m}`); hits++; }
    }
  });
}
console.log(`scanned ${files.length} files, ${hits} hits`);
process.exit(hits ? 1 : 0);
