'use strict';
// LaTeX -> SVG（纯矢量 <path>，fontCache:'none'，无 <use>/<text>）。
// stdin: {"items":[{"id":"f0","tex":"...","display":false}]}
// stdout: {"ok":true,"packages":[...],"results":{"f0":{ok,error,svg,width_ex,height_ex,valign_ex,viewBox}}}
//
// 关键：必须先 require 各包的 Configuration 模块，否则 new TeX({packages:[...]}) 会静默忽略包名
// （现象：pmatrix/cases/aligned/lVert 报 Unknown environment / Missing delimiter）。
const fs = require('fs');
const path = require('path');

const MJ = path.join(__dirname, 'vendor', 'mathjax', 'js');

const CONFIG = {
  base: 'base/BaseConfiguration.js',
  ams: 'ams/AmsConfiguration.js',
  cases: 'cases/CasesConfiguration.js',
  mathtools: 'mathtools/MathtoolsConfiguration.js',
  braket: 'braket/BraketConfiguration.js',
  physics: 'physics/PhysicsConfiguration.js',
  boldsymbol: 'boldsymbol/BoldsymbolConfiguration.js',
  unicode: 'unicode/UnicodeConfiguration.js',
  textmacros: 'textmacros/TextMacrosConfiguration.js',
  textcomp: 'textcomp/TextCompConfiguration.js',
  cancel: 'cancel/CancelConfiguration.js',
  upgreek: 'upgreek/UpgreekConfiguration.js',
  verb: 'verb/VerbConfiguration.js',
  newcommand: 'newcommand/NewcommandConfiguration.js',
  noundefined: 'noundefined/NoUndefinedConfiguration.js',
  configmacros: 'configmacros/ConfigMacrosConfiguration.js',
  color: 'color/ColorConfiguration.js',
};

const loaded = [];
const loadErrors = [];
for (const [name, rel] of Object.entries(CONFIG)) {
  try { require(path.join(MJ, 'input', 'tex', rel)); loaded.push(name); }
  catch (e) { loadErrors.push(name + ': ' + (e && e.code ? e.code : e)); }
}

const { mathjax } = require(path.join(MJ, 'mathjax.js'));
const { TeX } = require(path.join(MJ, 'input', 'tex.js'));
const { SVG } = require(path.join(MJ, 'output', 'svg.js'));
const { liteAdaptor } = require(path.join(MJ, 'adaptors', 'liteAdaptor.js'));
const { RegisterHTMLHandler } = require(path.join(MJ, 'handlers', 'html.js'));

const adaptor = liteAdaptor();
RegisterHTMLHandler(adaptor);
const tex = new TeX({ packages: loaded });
const svgOut = new SVG({ fontCache: 'none' });
const doc = mathjax.document('', { InputJax: tex, OutputJax: svgOut });

function num(s) {
  const m = /(-?\d*\.?\d+)/.exec(s || '');
  return m ? parseFloat(m[1]) : null;
}

function convert(texStr, display) {
  try {
    const node = doc.convert(texStr, { display: !!display });
    const s = adaptor.innerHTML(node);
    const head = s.slice(0, 500);
    const w = /width="([^"]+)"/.exec(head);
    const h = /height="([^"]+)"/.exec(head);
    const va = /vertical-align:\s*([^;"]+)/.exec(head);
    const vb = /viewBox="([^"]+)"/.exec(head);
    const isErr = /data-mml-node="merror"/.test(s);
    let errText = null;
    if (isErr) {
      const t = /<text[^>]*>([\s\S]*?)<\/text>/.exec(s);
      errText = t ? t[1].replace(/<[^>]+>/g, '').slice(0, 160) : 'merror';
    }
    return {
      ok: !isErr,
      error: errText,
      svg: s,
      width_ex: w ? num(w[1]) : null,
      height_ex: h ? num(h[1]) : null,
      valign_ex: va ? num(va[1]) : 0,
      viewBox: vb ? vb[1] : null,
      paths: (s.match(/<path/g) || []).length,
    };
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e).slice(0, 200), svg: null };
  }
}

let raw = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (d) => { raw += d; });
process.stdin.on('end', () => {
  let req;
  try { req = JSON.parse(raw || '{}'); }
  catch (e) {
    process.stdout.write(JSON.stringify({ ok: false, error: 'bad json: ' + e.message }));
    return;
  }
  const results = {};
  for (const it of (req.items || [])) {
    results[it.id] = convert(it.tex, it.display);
  }
  process.stdout.write(JSON.stringify({
    ok: true,
    packages: loaded,
    loadErrors: loadErrors,
    results: results,
  }));
});
