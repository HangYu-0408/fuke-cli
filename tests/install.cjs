// Run with "npm test" in a checkout. Exercise the actual npm tarball, outside the source tree.
const { spawnSync } = require("node:child_process");
const assert = require("node:assert/strict");
const path = require("node:path");
const os = require("node:os");
const fs = require("node:fs");
const meta = require("../package.json");

const root = path.resolve(__dirname, "..");
const work = fs.mkdtempSync(path.join(os.tmpdir(), "fuke 验收-"));
const join = (...parts) => path.join(work, ...parts);
const agent = join("Agent 用户");
const config = join("配置");
const env = { ...process.env, CODEX_HOME:agent, FUKE_HOME:config, FUKE_SKILLS_DIR:"", FUKE_STORE:"file" };
for (const k of Object.keys(env))
  if (k.startsWith("FUKE_") && !["FUKE_PYTHON","FUKE_HOME","FUKE_STORE","FUKE_SKILLS_DIR"].includes(k))
    delete env[k];

function run(args, cwd = work) {
  const r = spawnSync(process.execPath, args, { env, cwd, windowsHide:true, encoding:"utf8" });
  if (r.error) throw r.error;
  assert.equal(r.status, 0, [args.join(" "), r.stdout, r.stderr].join("\n"));
  return r.stdout.trim();
}
const npm = process.env.npm_execpath;
const prefix = join("工具");
const pkg = path.join(prefix, process.platform === "win32" ? "" : "lib", "node_modules", meta.name);
const cli = (...args) => run([path.join(pkg,"bin","fuke.cjs"), ...args]);
const obj = (...args) => JSON.parse(cli(...args, "--json"));
const skill = path.join(agent, "skills", "fuke");
function install(tar) {
  // npm 12 identifies local tarballs by their file spec, registry packages by name.
  const source = "file:" + tar.replaceAll("\\", "/");
  run([npm, "install", "--global", "--prefix", prefix, "--no-fund", "--no-audit",
       "--allow-scripts=" + source, tar]);
  assert.equal(cli("--version"), "fuke " + meta.version);
  assert.equal(fs.readFileSync(path.join(skill,"VERSION"),"utf8").trim(), meta.version);
  assert.ok(fs.existsSync(path.join(skill, "SKILL.md")));
  assert.ok(fs.existsSync(path.join(skill, "docs", "follow.md")));
  assert.ok(fs.existsSync(path.join(skill, "references", "智能体写作.md")));
  const files = ["README.md", "SKILL.md"];
  for (const folder of ["references", "docs"]) {
    for (const name of fs.readdirSync(path.join(skill,folder)))
      if (name.endsWith(".md")) files.push(path.join(folder,name));
  }
  for (const file of files) {
    const md = fs.readFileSync(path.join(skill,file),"utf8");
    for (const [,link] of md.matchAll(/\]\(([^)#]+)(?:#[^)]*)?\)/g)) {
      if (!link.includes("://"))
        assert.ok(fs.existsSync(path.resolve(skill,path.dirname(file),link)), file+" → "+link);
    }
  }
  assert.ok(fs.existsSync(path.join(prefix, process.platform === "win32" ? "fuke.cmd" : "bin/fuke")));
}
try {
  // npm 11 returns an array, npm 12 keys the same entries by package name.
  const [pack] = Object.values(JSON.parse(run([npm,"pack","--json","--pack-destination",work],root)));
  const tar = join(pack.filename);
  assert.equal(pack.name, "fuke-cli");
  assert.ok(!meta.private);
  assert.ok(!pack.files.some(f => /^(开发资料|交接资料|tests|AGENTS\.md)|__pycache__/.test(f.path)));
  assert.ok(!pack.files.some(f => /\/(?:_catalog|_ops)_links\.py$/.test(f.path)));
  assert.ok(!pack.files.some(f => /\/addons\/(?:_?(?:report|insight|diagnose|usage)|platform\.|price\.|_assistant\/price)|docs\/(?:platform|insight|report|diagnose|coverage|usage)\.md|客服质检|开放平台与查价/.test(f.path)));
  assert.ok(pack.files.some(f => f.path === "src/fuke/assets/log-proxy-ca.pem"));
  install(tar);
  cli("env","set","测试","https://demo.invalid/csrc/api/v1");
  const before = fs.readFileSync(path.join(config, "settings.json"));
  const note = path.join(skill, "docs", "report.md");
  fs.writeFileSync(note, "保留用户自己写的内容");
  install(tar);
  assert.equal(fs.readFileSync(note, "utf8"), "保留用户自己写的内容");
  assert.deepEqual(fs.readFileSync(path.join(config,"settings.json")), before);
  const domains = ["env","auth","customer","shop","knowledge","goods","agent","open",
    "kb","ops","chat","follow","catalog","author","directory"];
  assert.doesNotMatch(cli("--help"), /^\s*(?:report|diagnose|usage|insight|price|find|platform)\s+/m);
  for (const domain of domains)
    assert.match(cli(domain,"--help"), /usage:/);
  const operations = cli("ops","--help");
  assert.doesNotMatch(operations, /shop-add|platform-link|erp-link|erp-refresh|company|import-receipt|file-logs/);
  assert.match(operations, /shop-state/);
  assert.match(cli("goods","--help"), /delete-all/);
  const agent = cli("agent","--help");
  assert.match(agent, /query-sls-trace/);
  assert.match(agent, /search-sls-logs/);
  assert.doesNotMatch(agent, /price-|查价/);
  for (const action of ["industries","subscribe","unsubscribe","authorizations","erp-accounts"])
    assert.ok(operations.includes(action), action);
  const catalog = cli("catalog","--help");
  assert.match(catalog, /auth-status/);
  assert.doesNotMatch(catalog, /auth-link/);
  const open = cli("open","--help");
  assert.match(open, /openapi-create/);
  assert.doesNotMatch(open, /mcp-(test|update|discover|create)/i);
  const routes = obj("open","routes");
  assert.ok(routes["openapi-update"]);
  assert.doesNotMatch(JSON.stringify(routes), /mcp|stats/i);
  const xlsx = join("初始化 表.xlsx");
  cli("kb","template","-o",xlsx);
  const intake = obj("init","read","--input",xlsx);
  assert.equal(intake.items.length, 41);
  assert.ok(intake.items.some(i => i.question.includes("产地")));
  const example = path.join(pkg,"docs","examples","snapshot.json");
  const local = JSON.parse(cli("--profile","未登录","--json","knowledge","list","--snapshot",example));
  assert.equal(local.summary.matched, 4);
  const book = obj("knowledge","rebuild","--snapshot",example,"--output-dir",join("知识"));
  assert.equal(book.output_data_rows, 4);
  assert.ok(fs.existsSync(book.xlsx));
  assert.equal(obj("kb","review","--snapshot",example).summary.active_checked, 4);
  assert.equal(obj("kb","list","--repository","custom","--snapshot",example).summary.matched, 2);
  assert.match(cli("ops","qa-triggers","--help"), /--auto-send-types/);
  assert.deepEqual(obj("ops","product-knowledge","--commodity-id","101","--preview").commodity_ids,[101]);
  assert.equal(obj("ops","qa-triggers","--shop-id","101","--data","[]","--preview").sent,false);
  assert.equal(obj("knowledge","duplicates","--snapshot",example).summary.scanned,4);
  const file = join("查重候选.json");
  const audit = join("重复及冲突.xlsx");
  assert.equal(obj("kb","duplicates","--snapshot",example,"--out",file).summary.candidate_groups,2);
  const verdicts = join("判定.json");
  fs.writeFileSync(verdicts, JSON.stringify([{kind:"冲突",refs:[1,2],reason:"测试分组"}]));
  const report = obj("kb","duplicates","--candidates",file,"--items-file",verdicts,"--out",audit);
  assert.equal(report.summary.conflict_items,2);
  assert.ok(fs.existsSync(audit));
  const instructions = fs.readFileSync(path.join(skill,"SKILL.md"),"utf8");
  for (const action of ["kb duplicates","ops product-knowledge","ops qa-triggers","--auto-send-types"])
    assert.ok(instructions.includes(action), action);
  const csv = join("话术.csv");
  fs.writeFileSync(csv, "场景编号,任务名,轮次,话术\n1,跟单,1,您好您好\n");
  assert.equal(obj("follow","convert","-f",csv).items[0].contents[0].content, "您好您好");
  assert.equal(obj("kb","find","您好",csv,"--field","话术").occurrences, 2);
  console.log(`安装、更新、配置保留、技能、${domains.length} 组命令、41 题表、知识库维护、跟单与高亮通过`);
} finally {
  if (process.platform === "win32") {
    const script = '$p = (Resolve-Path -LiteralPath $env:FUKE_TEST_DIR -ErrorAction Stop).Path; ' +
      'if (($p -eq $env:FUKE_TEST_DIR) -and ((Split-Path -Leaf $p) -like "fuke *")) {Remove-Item -LiteralPath $p -Recurse -ErrorAction Stop}';
    const r = spawnSync("powershell.exe", ["-NoProfile","-NonInteractive","-Command",script],
      {windowsHide:true, env:{...env,FUKE_TEST_DIR:work}});
    if (r.status !== 0) console.warn("临时测试目录未清理",work);
  } else fs.rmSync(work,{recursive:true});
}
