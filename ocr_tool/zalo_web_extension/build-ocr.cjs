const {mkdirSync, copyFileSync, readdirSync} = require('node:fs');
const {join, dirname} = require('node:path');

const dest = join(__dirname, 'vendor');
mkdirSync(dest, {recursive: true});
const tesseract = dirname(require.resolve('tesseract.js/package.json'));
const core = dirname(require.resolve('tesseract.js-core/package.json'));
for (const file of ['tesseract.min.js', 'worker.min.js']) {
  copyFileSync(join(tesseract, 'dist', file), join(dest, file));
}
for (const [source, name] of [[tesseract, 'tesseract.js'], [core, 'tesseract.js-core']]) {
  for (const file of readdirSync(source).filter(file => /^(LICENSE|NOTICE)(\.|$)/i.test(file))) {
    copyFileSync(join(source, file), join(dest, name + '-' + file));
  }
}
for (const file of readdirSync(core).filter(file => /^tesseract-core.*\.wasm(?:\.js)?$/.test(file))) {
  copyFileSync(join(core, file), join(dest, file));
}
for (const lang of ['eng', 'vie']) {
  copyFileSync(join(__dirname, '..', 'tessdata', lang + '.traineddata'), join(dest, lang + '.traineddata'));
}
copyFileSync(join(__dirname, '..', 'LICENSE-tessdata.txt'), join(dest, 'LICENSE-tessdata.txt'));
