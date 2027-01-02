'use strict';
// The connect window's two calls to the app. The page is ours (desktop/connect.html); it loads nothing else.
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('arthurConnect', {
  now: () => ipcRenderer.invoke('connect:now'),
  to: address => ipcRenderer.invoke('connect:to', String(address)),
});
