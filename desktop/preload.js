'use strict';
// The notch page's only way to the wake service: a few named calls, nothing else from Node.
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('arthurDesktop', {
  onEvent: fn => ipcRenderer.on('arthur:event', (_e, ev) => fn(ev)),
  utterance: id => ipcRenderer.invoke('arthur:utterance', String(id)),
  setMic: on => ipcRenderer.send('arthur:mic', !!on),
  confirm: answer => ipcRenderer.send('arthur:confirm', String(answer)),
  speaking: on => ipcRenderer.send('arthur:speaking', !!on),
  openCenter: p => ipcRenderer.send('arthur:center', typeof p === 'string' ? p : ''),
  hide: () => ipcRenderer.send('arthur:hide'),
});
