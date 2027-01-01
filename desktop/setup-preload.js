'use strict';
// The setup window's one call to the app. The page is ours (desktop/setup.html); it loads nothing else.
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('arthurSetup', { call: (what, data) => ipcRenderer.invoke('setup:call', String(what), data) });
