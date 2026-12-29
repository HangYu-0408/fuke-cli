#!/usr/bin/env node
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const { spawnSync } = require("node:child_process");
const root = path.resolve(__dirname, "..");
const env = process.env;
const version = require("../package.json").version;
const argv = process.argv.slice(2);
const run = (cmd, args, opts) => spawnSync(cmd, args, { windowsHide: true, ...opts });

function python() {
  const py = [["python3"], ["python"]];
  const choices = process.platform === "win32" ? [["py", "-3"], ["python"], ["python3"]] : py;
  if (env.FUKE_PYTHON) choices.unshift([env.FUKE_PYTHON]);
  for (const [cmd, ...args] of choices) {
    const probe = run(cmd, [...args, "-I", "-c", "import sys;sys.exit(sys.version_info < (3,10))"], {stdio:"ignore"});
    if (probe.status === 0) return [cmd, ...args];
  }
  console.error("福客 CLI 需要 Python 3.10 或更高版本。请安装 Python，或用 FUKE_PYTHON 指定解释器路径。");
  process.exit(1);
}

// Retire only unchanged documents shipped by earlier versions, leaving personal notes alone.
const retired = {
  "docs/diagnose.md": [
    "3661fc6e7c4f20a5fa1897bf"
  ],
  "docs/insight.md": [
    "210865e207e3efd67b49d767"
  ],
  "docs/platform.md": [
    "8d109c8c8300f1891d5eb6b2",
    "613895b395c8f8ebbc0fcab5"
  ],
  "docs/report.md": [
    "03d08cea458846afbc09e152",
    "e70b12a964cbedb9420fee1e"
  ],
  "docs/usage.md": [
    "f869842d833ac5e2b5d12c2e"
  ],
  "docs/coverage.md": [
    "7b9576f97c76965411690c43",
    "57a59719874569e9a876a60c",
    "ca7b2b35df6ac4557fb5d762"
  ],
  "references/店铺初始化.md": [
    "d4dc4ba3f6b60ca768a9f2a1"
  ],
  "references/开放平台与查价.md": [
    "3390d595a89b171712f1b7ed"
  ],
  "references/客服质检.md": [
    "b6826efd0a628527fe1b6293"
  ]
};
function retireDocs(target) {
  const root = fs.realpathSync(target);
  const old = [];
  for (const [name, hashes] of Object.entries(retired)) {
    const file = path.resolve(root, name);
    if (!fs.existsSync(file) || fs.realpathSync(file) !== file || !fs.lstatSync(file).isFile()) continue;
    const hash = require("node:crypto").createHash("sha256").update(fs.readFileSync(file,"utf8").replaceAll("\r\n","\n")).digest("hex");
    if (hashes.includes(hash.slice(0,24))) old.push(file);
  }
  if (old.length && process.platform === "win32") {
    const script = 'foreach ($file in ($env:FUKE_OLD_DOCS | ConvertFrom-Json)) { ' +
      'if ((Get-Item -LiteralPath $file).FullName -eq $file) { Remove-Item -LiteralPath $file -ErrorAction Stop } }';
    const r = run("powershell.exe", ["-NoProfile","-NonInteractive","-Command",script],
                  { env:{...env, FUKE_OLD_DOCS:JSON.stringify(old)} });
    if (r.status !== 0) console.warn("旧版说明有未清理项，当前操作请以 SKILL.md 为准。");
  } else {
    for (const file of old) fs.unlinkSync(file);
  }
}

function main() {
  const [cmd, ...args] = python();
  const setup = argv[0] === "setup";
  const start = 'import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module("fuke",run_name="__main__")';
  const child = run(cmd, [...args, "-I", "-B", "-X", "utf8", "-c", start,
    path.join(root, "src"), ...(setup ? ["--version"] : argv)], {stdio:"inherit"});
  if (child.error) throw child.error;
  if (!setup || child.status !== 0) return child.status ?? 1;

  const skills = env.FUKE_SKILLS_DIR || (env.CODEX_HOME ? path.join(env.CODEX_HOME, "skills")
                  : path.join(os.homedir(), ".agents", "skills"));
  const target = path.resolve(skills, "fuke");
  const source = path.join(root, "skills", "fuke");
  if (fs.existsSync(target)) retireDocs(target);
  fs.cpSync(source, target, { recursive:true });
  fs.cpSync(path.join(root, "docs"), path.join(target, "docs"), { recursive:true, filter:src=>path.basename(src)!=="coverage.md" });
  fs.copyFileSync(path.join(root, "README.md"), path.join(target, "README.md"));
  for (const file of ["README.md","docs/author.md","SKILL.md"]) {
    const dest = path.join(target, file);
    const md = fs.readFileSync(dest, "utf8")
      .replaceAll("](../skills/fuke/references/", "](../references/")
      .replaceAll("](skills/fuke/SKILL.md)", "](SKILL.md)")
      .replaceAll("](../../docs/", "](docs/");
    fs.writeFileSync(dest, md);
  }
  fs.writeFileSync(path.join(target, "VERSION"), version + "\n");
  console.log("已同步福客技能到 " + target);
  return 0;
}

process.exitCode = main();
