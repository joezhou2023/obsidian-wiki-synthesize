/* Helper: prepare vault retrieval index.
   Callable by main.js via node <this-path> <VAULT_ROOT> [optional-file-path]
   Pipeline:
     - Full mode (no file path): contextual-prefix --all → bm25-index build
     - Incremental mode (file path given): contextual-prefix <that-file> → bm25-index build
   All scripts are bundled inside the plugin, no external dependencies.
*/

const path = require('path');
const fs = require('fs');
const { spawn } = require('child_process');

const SCRIPT_DIR = path.dirname(process.argv[1]);
const RETRIEVAL_DIR = path.join(SCRIPT_DIR, 'scripts', 'retrieval');

function runPython(scriptPath, args) {
  return new Promise((resolve, reject) => {
    const child = spawn('python', [scriptPath, ...args], { windowsHide: true });
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', (d) => { stdout += d.toString(); });
    child.stderr.on('data', (d) => { stderr += d.toString(); });
    child.on('error', (err) => reject(err));
    child.on('close', (code) => {
      if (code === 0) resolve({ stdout, stderr });
      else reject(new Error(`exit code=${code}\nSTDERR=${stderr}\nSTDOUT=${stdout}`));
    });
  });
}

async function main() {
  const vaultRoot = process.argv[2];
  const singleFilePath = process.argv[3] || '';  // optional: incremental mode
  if (!vaultRoot) {
    console.error('Usage: node run-prep-retrieval.js <VAULT_ROOT> [optional-file-path]');
    process.exit(2);
  }

  const ctxScript = path.join(RETRIEVAL_DIR, 'contextual-prefix.py');
  const bm25Script = path.join(RETRIEVAL_DIR, 'bm25-index.py');

  if (singleFilePath) {
    // Incremental mode: re-chunk just this one file, then rebuild BM25
    console.log(`Incremental: chunking ${singleFilePath}...`);
    await runPython(ctxScript, ['--vault-root', vaultRoot, singleFilePath]);
    console.log('  -> Chunk updated. Rebuilding BM25 index...');
    await runPython(bm25Script, ['--vault-root', vaultRoot, 'build']);
    console.log('incremental prep done');
    return;
  }

  // Full prep mode
  const vaultMeta = path.join(vaultRoot, '.vault-meta');
  const chunksDir = path.join(vaultMeta, 'chunks');
  const bm25Index = path.join(vaultMeta, 'bm25', 'index.json');

  // Step 1: Generate contextual chunks if chunks dir missing or empty
  if (!fs.existsSync(chunksDir) || fs.readdirSync(chunksDir).length === 0) {
    console.log('Step 1: Generating contextual chunks...');
    await runPython(ctxScript, ['--vault-root', vaultRoot, '--all', '--no-llm']);
    console.log('  -> Chunks generated.');
  } else {
    console.log('Step 1: Chunks already exist, skipping.');
  }

  // Step 2: Build BM25 index if missing
  if (!fs.existsSync(bm25Index)) {
    console.log('Step 2: Building BM25 index...');
    await runPython(bm25Script, ['--vault-root', vaultRoot, 'build']);
    console.log('  -> BM25 index built.');
  } else {
    console.log('Step 2: BM25 index already exists, skipping.');
  }

  console.log('retrieval prep done');
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
