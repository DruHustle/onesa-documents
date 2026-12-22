// Offline release tool. Run only on the reviewed Onesa AI commit.
// Uses React and react-dom 19.3.1 and esbuild 0.28.2. The publisher needs only Python.
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const React = require('react');
const {renderToString} = require('react-dom/server');
const {transformSync} = require('esbuild');
const revision = '148f1aace44f321cf115517bcd2253973c351039';
const read = file => execFileSync('git', ['-C', process.argv[2], 'show', revision+':'+file], {encoding:'utf8'});
const summaries = {};
for (const slug of ['company-portal','quickstart','release-notes','roadmap','troubleshooting']) {
  const md = read('docs/public/'+slug+'.md');
  const description = JSON.parse(md.match(/^description: (".*")$/m)[1]);
  summaries[slug] = description.replace('Set up the Onesa AI Platform','Set up Onesa AI').replaceAll('Onesa AI Platform','Onesa AI');
}
const pages = {};
const corrections = [
  ['sign in through the Company Portal.', 'sign in with your Onesa account.'],
  ['On the second run, inspect the tool result for a count of three.', 'On the second run, the tool result shows 7 words, because the tool counts your whole question.'],
];
for (const route of ['assistant','tutorials']) {
  const help = route === 'assistant';
  const src = read('onesa-ai-platform-frontend/apps/docs/src/pages/'+(help?'assistant':'public-tutorials')+'.tsx');
  // Only the public, static help component belongs in the standalone edition.
  let body = help ? src.slice(src.indexOf('function PublicHelp()'),src.indexOf('export default function Assistant'))
                    : src.slice(src.indexOf('const lessons =')).replace('export default function','function');
  // Reviewed corrections to the pinned text. Each must match once.
  for (const [from, to] of help ? [] : corrections) {
    if (body.split(from).length !== 2) throw new Error('Correction no longer matches: ' + from);
    body = body.replace(from, to);
  }
  const component = help ? 'PublicHelp' : 'Tutorials';
  const code = transformSync(body,{loader:'tsx',jsx:'transform',target:'es2020',legalComments:'none',charset:'utf8'}).code;
  const Link = ({to,children})=>React.createElement('a',{href:to},children);
  let title, description;
  const Layout = props=>{({title,description}=props);return props.children;};
  const hooks='const {useState,useEffect}=React;\n';
  const Page = new Function('React','Layout','Link',hooks+code+'\nreturn '+component)(React,Layout,Link);
  const markup = renderToString(React.createElement(Page));
  // Bind to the same React, Layout and Link instances as the pinned public shell.
  const [chunk,id] = help ? [6103,97300] : [6015,26388];
  const script = '"use strict";(self.webpackChunkonesa_docs=self.webpackChunkonesa_docs||[]).push([['+chunk+'],{'+id+'(module,exports,load){\n'
    +'load.r(exports);load.d(exports,{default:()=>'+component+'});\n'
    +'const React=load(96540),Layout=load(26813).A,Link=load(28774).A;\n'+hooks+code+'}}]);\n';
  pages[route]={title,description,markup,script};
}
fs.writeFileSync(path.join(__dirname,'../discovery.json'),JSON.stringify({revision,summaries,pages},null,2)+'\n');
