chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === "APILO_POLL") {
    fetch("http://127.0.0.1:8765/next", {cache:"no-store"})
      .then(r => r.json())
      .then(command => sendResponse({command}))
      .catch(() => sendResponse({command:null, bridgeOffline:true}));
    return true;
  }
  if (msg && msg.type === "APILO_RESULT") {
    fetch("http://127.0.0.1:8765/result", {
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify(msg.result || {})
    }).catch(()=>{});
  }
});
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === "APILO_FRAME_STATUS") {
    fetch("http://127.0.0.1:8765/frame-status", {
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({
        status:msg.status || {},
        tabId:sender.tab ? sender.tab.id : null,
        frameId:sender.frameId,
        tabUrl:sender.tab ? sender.tab.url : ""
      })
    }).catch(()=>{});
  }
});
