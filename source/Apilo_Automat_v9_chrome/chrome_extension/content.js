(() => {
  if (window.__apiloAutomatExtensionLoaded) return;
  window.__apiloAutomatExtensionLoaded = true;

  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  function hasApiloParcelForm() {
    return !!document.querySelector('input[id^="warehousebundle_shipment_shipments_"][id$="_shipmentParcels_0_weight"]');
  }

  let lastPollAt = 0;
  async function poll() {
    const now = Date.now();
    if (now - lastPollAt < 700) return;
    lastPollAt = now;
    const fields = getParcelFieldIndices();
    try {
      // Report each frame's state to the desktop bridge. This lets the app
      // distinguish "extension absent" from "extension loaded but no form".
      chrome.runtime.sendMessage({
        type:"APILO_FRAME_STATUS",
        status:{
          href:String(location.href || ""),
          isTop:window === window.top,
          hasForm:fields.length > 0,
          fieldCount:fields.length,
          fieldIds:fields.slice(0,8).map(i => "warehousebundle_shipment_shipments_" + i + "_shipmentParcels_0_weight")
        }
      }).catch(()=>{});
      if (!hasApiloParcelForm()) return;
      const response = await chrome.runtime.sendMessage({type:"APILO_POLL"});
      if (response && response.command && response.command.action === "fill_orders") {
        await fillOrders(response.command.orders || []);
      } else if (response && response.bridgeOffline) {
        chrome.runtime.sendMessage({type:"APILO_FRAME_STATUS",status:{bridgeOffline:true,href:String(location.href||""),isTop:window===window.top}});
      }
    } catch (error) {
      chrome.runtime.sendMessage({type:"APILO_FRAME_STATUS",status:{pollError:String(error),href:String(location.href||""),isTop:window===window.top}}).catch(()=>{});
    }
  }

  function cleanText(value) {
    return String(value || "").replace(/\u00a0/g, " ").replace(/\s+/g, " ").trim();
  }

  function findOrderText(orderId) {
    const id = cleanText(orderId);
    if (!id) return null;

    // Apilo may place status badges / extra text inside the same link as the ID.
    // Therefore search by contained ID, not only exact text equality.
    const nodes = Array.from(document.querySelectorAll("a,span,div,td,th,strong"))
      .filter(el => el.getClientRects().length && cleanText(el.textContent).includes(id));
    if (nodes.length) {
      nodes.sort((a,b) => cleanText(a.textContent).length - cleanText(b.textContent).length);
      return nodes[0];
    }

    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let textNode;
    while ((textNode = walker.nextNode())) {
      if (cleanText(textNode.nodeValue).includes(id)) return textNode.parentElement;
    }
    return null;
  }

  function visibleInputs(el) {
    return Array.from(el.querySelectorAll('input:not([type="hidden"])'))
      .filter(input => input.getClientRects().length &&
        !["radio","checkbox","button","submit"].includes((input.type || "").toLowerCase()));
  }

  function findOrderPanel(orderNode, orderId, carrier) {
    const id = cleanText(orderId);
    let el = orderNode;
    let best = null;
    // First choice: closest ancestor containing both this order number and the
    // parcel section heading. Do not assume that all four inputs are ordinary
    // text inputs; Apilo may wrap them or render them as number inputs.
    for (let i=0; i<36 && el; i++, el=el.parentElement) {
      const text = cleanText(el.innerText || el.textContent);
      if (!text.includes(id)) continue;
      if (/waga/i.test(text) && visibleInputs(el).length >= 1) {
        best = el;
        // Prefer the smallest ancestor which also includes the dimensions label
        // for non-InPost carriers.
        if (/inpost/i.test(carrier || "") || /wymiary/i.test(text)) return el;
      }
    }
    if (best) return best;

    // Fallback: nearest ancestor with the order ID and any visible editable input.
    el = orderNode;
    for (let i=0; i<24 && el; i++, el=el.parentElement) {
      const text = cleanText(el.innerText || el.textContent);
      if (text.includes(id) && visibleInputs(el).length) return el;
    }
    return null;
  }

  function findWeightInput(panel) {
    const inputs = visibleInputs(panel);
    if (!inputs.length) return null;

    for (const input of inputs) {
      const meta = [
        input.getAttribute("placeholder"), input.getAttribute("aria-label"),
        input.getAttribute("name"), input.id,
        input.labels && Array.from(input.labels).map(x => x.innerText).join(" "),
        input.parentElement && input.parentElement.innerText,
        input.parentElement && input.parentElement.parentElement && input.parentElement.parentElement.innerText
      ].filter(Boolean).join(" ").toLowerCase();
      if (/waga|weight/.test(meta)) return input;
    }
    // The Apilo parcel block orders the weight input before dimension inputs.
    return inputs[0];
  }

  function setCarrierDimensions(panel, dimension, weightInput) {
    const wanted = String(dimension || "").toUpperCase().replace(/\s/g, "");
    const values = wanted === "30X20X5" ? ["30","20","5"] :
                   wanted === "30X20X15" ? ["30","20","15"] :
                   wanted === "30X30X30" ? ["30","30","30"] :
                   wanted === "30X30X15" ? ["30","30","15"] : null;
    if (!values) return false;

    const inputs = visibleInputs(panel);
    const weightIndex = inputs.indexOf(weightInput);
    if (weightIndex < 0) return false;

    // Every non-InPost Apilo carrier uses the same parcel widget:
    // weight followed by three ordinary inputs for length, width and height.
    // This applies to Orlen, DPD, DHL, One Allegro, Pocztex and any other
    // non-InPost carrier shown in the shipment form.
    const dims = inputs.slice(weightIndex + 1, weightIndex + 4);
    if (dims.length !== 3) return false;
    for (let i=0; i<3; i++) setInputValue(dims[i], values[i]);
    return true;
  }

  function setInputValue(input, value) {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    setter.call(input, value);
    input.dispatchEvent(new Event("input", {bubbles:true}));
    input.dispatchEvent(new Event("change", {bubbles:true}));
    input.dispatchEvent(new Event("blur", {bubbles:true}));
  }

  function normalizeSize(text) {
    return String(text || "").toUpperCase().replace(/[×X]/g, "X").replace(/\s/g, "").replace(/CM/g, "");
  }

  function selectDimension(panel, dimension) {
    const wanted = normalizeSize(dimension);
    const scopes = [panel, panel.parentElement, panel.parentElement && panel.parentElement.parentElement].filter(Boolean);

    for (const scope of scopes) {
      const labels = Array.from(scope.querySelectorAll("label"));
      for (const label of labels) {
        const text = normalizeSize(label.innerText || label.textContent);
        if (text.includes(wanted)) {
          label.click();
          const input = label.querySelector('input[type="radio"],input[type="checkbox"]');
          if (input && !input.checked) input.click();
          return true;
        }
      }

      const radios = Array.from(scope.querySelectorAll('input[type="radio"]'));
      for (const radio of radios) {
        const associated = radio.closest("label") ||
          (radio.id && scope.querySelector('label[for="' + CSS.escape(radio.id) + '"]'));
        const meta = normalizeSize([
          radio.value, radio.getAttribute("aria-label"),
          associated && (associated.innerText || associated.textContent)
        ].filter(Boolean).join(" "));
        if (meta.includes(wanted)) {
          radio.click();
          radio.dispatchEvent(new Event("change", {bubbles:true}));
          return true;
        }
      }

      const selects = Array.from(scope.querySelectorAll("select"));
      for (const select of selects) {
        const option = Array.from(select.options).find(opt => normalizeSize(opt.textContent + " " + opt.value).includes(wanted));
        if (option) {
          select.value = option.value;
          select.dispatchEvent(new Event("input", {bubbles:true}));
          select.dispatchEvent(new Event("change", {bubbles:true}));
          return true;
        }
      }

      const nodes = Array.from(scope.querySelectorAll("span,div,button"));
      for (const node of nodes) {
        const text = normalizeSize(node.innerText || node.textContent);
        if (text.includes(wanted) && node.getClientRects().length && node.children.length < 4) {
          node.click();
          return true;
        }
      }
    }
    return false;
  }

  function getParcelFieldIndices() {
    const prefix = "warehousebundle_shipment_shipments_";
    const suffix = "_shipmentParcels_0_weight";
    return Array.from(document.querySelectorAll('input[id^="' + prefix + '"][id$="' + suffix + '"]'))
      .map(el => {
        const match = el.id.match(/^warehousebundle_shipment_shipments_(\d+)_shipmentParcels_0_weight$/);
        return match ? Number(match[1]) : null;
      })
      .filter(n => n !== null)
      .sort((a,b) => a-b);
  }

  function getParcelFieldsByIndex(index) {
    const base = "warehousebundle_shipment_shipments_" + index + "_shipmentParcels_0_";
    const get = suffix => {
      const el = document.getElementById(base + suffix);
      return el && el.getClientRects().length ? el : null;
    };
    return {
      weight: get("weight"),
      length: get("length"),
      width: get("width"),
      height: get("height")
    };
  }

  function setCarrierFieldsDirect(fields, order) {
    if (!fields.weight) return "brak pola wagi o identyfikatorze Apilo";
    const weight = Number(order.weight);
    if (!Number.isFinite(weight) || weight <= 0) return "nieprawidłowa waga";
    setInputValue(fields.weight, weight.toFixed(3).replace(".", ","));

    const dim = String(order.dimension || "").toUpperCase().replace(/\s/g, "");
    if (["30X20X5","30X20X15","30X30X30","30X30X15"].includes(dim)) {
      if (!fields.length || !fields.width || !fields.height) {
        return "znaleziono wagę, ale brakuje jednego z pól długość/szerokość/wysokość";
      }
      const values = {
        "30X20X5":["30","20","5"],
        "30X20X15":["30","20","15"],
        "30X30X30":["30","30","30"],
        "30X30X15":["30","30","15"]
      }[dim];
      setInputValue(fields.length, values[0]);
      setInputValue(fields.width, values[1]);
      setInputValue(fields.height, values[2]);
    }
    // For smaller non-InPost parcels dimension is intentionally left untouched.
    return null;
  }

  function findParcelIndexForOrder(orderId, parcelIndices) {
    const orderNode = findOrderText(orderId);
    if (!orderNode) return null;
    const matches = [];
    for (const index of parcelIndices) {
      const fields = getParcelFieldsByIndex(index);
      if (!fields || !fields.weight) continue;
      let el = orderNode;
      for (let depth = 0; depth < 40 && el; depth++, el = el.parentElement) {
        if (el.contains(fields.weight) && cleanText(el.innerText || el.textContent).includes(cleanText(orderId))) {
          matches.push({index, depth});
          break;
        }
      }
    }
    if (!matches.length) return null;
    // The nearest common container is the most specific association between
    // this order number and a parcel weight field. Refuse ambiguous matches.
    matches.sort((a,b) => a.depth - b.depth);
    if (matches.length > 1 && matches[0].depth === matches[1].depth) return null;
    return matches[0].index;
  }

  async function fillOrders(orders) {
    const result = {filled:0, missing:[], failed:[], completed:[], failed_ids:[], missing_ids:[]};
    const parcelIndices = getParcelFieldIndices();
    const matched = [];
    const usedIndices = new Set();

    // Imports can contain orders from several CSV files. Apilo's current tab
    // often shows only a subset. Match by order number to its own parcel row;
    // orders absent from this tab are reported as missing and left untouched.
    for (const order of orders) {
      const id = cleanText(order.id);
      const actualIndex = id ? findParcelIndexForOrder(id, parcelIndices) : null;
      if (actualIndex === null || actualIndex === undefined) {
        result.missing_ids.push(String(order.id || ''));
        result.missing.push(String(order.id || '') + ': nie ma tego zamówienia na aktualnej liście Apilo — pominięto');
        continue;
      }
      if (usedIndices.has(actualIndex)) {
        result.failed_ids.push(String(order.id || ''));
        result.failed.push(String(order.id || '') + ': niejednoznaczne przypisanie pola paczki; nic nie wpisano');
        continue;
      }
      usedIndices.add(actualIndex);
      matched.push({order, actualIndex});
    }

    // If the DOM cannot establish a unique row-to-field association, never
    // fall back to positional filling: that could put a weight on another order.
    for (const item of matched) {
      const fields = getParcelFieldsByIndex(item.actualIndex);
      if (!fields || !fields.weight) {
        const id = String(item.order.id || '');
        result.failed_ids.push(id);
        result.failed.push(id + ': nie znaleziono pola wagi dla dopasowanego zamówienia');
      }
    }

    for (const item of matched) {
      const order = item.order;
      const orderId = String(order.id || "");
      try {
        const actualIndex = item.actualIndex;
        const fields = getParcelFieldsByIndex(actualIndex);
        if (!fields || !fields.weight) {
          result.failed_ids.push(orderId);
          result.failed.push(orderId + ": brak pola wagi w pozycji " + (rowIndex + 1));
          continue;
        }

        const isInpost = /inpost/i.test(order.carrier || "");
        if (!isInpost) {
          const error = setCarrierFieldsDirect(fields, order);
          if (error) {
            result.failed_ids.push(orderId);
            result.failed.push(orderId + ": " + error);
            continue;
          }
          const expectedWeight = Number(order.weight).toFixed(3).replace(".", ",");
          const actualWeight = String(fields.weight.value || "").replace(".", ",");
          const dim = String(order.dimension || "").toUpperCase().replace(/\s/g, "");
          const expectedDims = {
            "30X20X5":["30","20","5"],
            "30X20X15":["30","20","15"],
            "30X30X30":["30","30","30"],
            "30X30X15":["30","30","15"]
          }[dim];
          const dimensionsOk = expectedDims
            ? fields.length && fields.width && fields.height &&
              fields.length.value === expectedDims[0] &&
              fields.width.value === expectedDims[1] &&
              fields.height.value === expectedDims[2]
            : true;
          if (actualWeight !== expectedWeight || !dimensionsOk) {
            result.failed_ids.push(orderId);
            result.failed.push(orderId + ": nie potwierdzono wpisania wagi lub wymiarów");
          } else {
            result.filled++;
            result.completed.push(orderId);
          }
          await sleep(500);
          continue;
        }

        const orderNode = findOrderText(orderId);
        if (!orderNode) {
          result.failed_ids.push(orderId);
          result.failed.push(orderId + ": nie znaleziono numeru zamówienia do wyboru gabarytu InPost");
          continue;
        }
        const panel = findOrderPanel(orderNode, orderId, order.carrier);
        if (!panel) {
          result.failed_ids.push(orderId);
          result.failed.push(orderId + ": nie znaleziono panelu InPost");
          continue;
        }
        const weight = Number(order.weight);
        if (!Number.isFinite(weight) || weight <= 0) {
          result.failed_ids.push(orderId);
          result.failed.push(orderId + ": nieprawidłowa waga");
          continue;
        }
        const expectedWeight = weight.toFixed(3).replace(".", ",");
        setInputValue(fields.weight, expectedWeight);
        const actualWeight = String(fields.weight.value || "").replace(".", ",");
        const dim = String(order.dimension || "").toUpperCase().replace(/\s/g, "");
        // miniKurier24 currently exposes the same A/B/C radio choices in Apilo
        // as shown in the user's shipment form. Do not try to fill obsolete
        // custom 30x10x5 fields for this service.
        if (actualWeight !== expectedWeight) {
          result.failed_ids.push(orderId);
          result.failed.push(orderId + ": nie potwierdzono wpisania wagi InPost");
        } else if (!["A","B","C"].includes(dim)) {
          result.failed_ids.push(orderId);
          result.failed.push(orderId + ": nieprawidłowy lub nieustalony gabaryt InPost");
        } else if (!selectDimension(panel, dim)) {
          result.failed_ids.push(orderId);
          result.failed.push(orderId + ": nie znaleziono gabarytu " + dim);
        } else {
          // Apilo may update the visible radio/label state asynchronously or
          // render a custom control whose checked property is not immediately
          // readable. A successful click plus a value written into the weight
          // field is the completion signal; do not reject it on a second DOM scan.
          await sleep(250);
          const weightWritten = String(fields.weight.value || "").replace(".", ",") === expectedWeight;
          if (weightWritten) {
            result.filled++;
            result.completed.push(orderId);
          } else {
            result.failed_ids.push(orderId);
            result.failed.push(orderId + ": nie udało się wpisać wagi do pola Apilo");
          }
        }
        await sleep(500);
      } catch (e) {
        result.failed_ids.push(orderId);
        result.failed.push(orderId + ": " + String(e).slice(0,120));
      }
    }
    chrome.runtime.sendMessage({type:"APILO_RESULT", result});
  }

  // Content script exists only in the Apilo tab; poll the desktop app while tab is open.
  setInterval(poll, 900);
  poll();
})();