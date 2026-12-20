(() => {
  const group = document.querySelector('#group');
  let busy = false;
  const node = (tag, text) => {
    const el = document.createElement(tag);
    el.textContent = text;
    return el;
  };
  function enableButtons() {
    document.querySelectorAll('.combined, .combined-group').forEach(button => button.hidden = false);
  }
  enableButtons();

  async function send(path, fields) {
    const response = await fetch(path, {method: 'POST', body: new URLSearchParams(fields)});
    if (!response.headers.get('content-type')?.includes('application/json')) {
      throw Error('Response unavailable. Check history before retrying.');
    }
    return response.json();
  }

  function updateCard(card, doc) {
    const replacement = doc.querySelector('[data-mac="' + card.dataset.mac + '"]');
    if (!replacement) return;
    const review = card.querySelector('.review');
    if (review) replacement.querySelector('.review')?.replaceWith(review);
    replacement.querySelector('details').open = card.querySelector('details').open;
    card.replaceChildren(...replacement.childNodes);
  }

  async function refresh(cards) {
    const response = await fetch(location.href);
    if (!response.ok || response.redirected) throw Error('Refresh the dashboard to check results.');
    const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
    const history = doc.querySelector('#histories');
    if (!history) throw Error('Please sign in again to view history.');
    document.querySelector('#histories').replaceWith(history);
    for (const card of cards) updateCard(card, doc);
    enableButtons();
    document.dispatchEvent(new Event('ypm:update'));
  }

  async function review(form, card) {
    const box = (card || group).querySelector('.review');
    const csrf = form.elements.csrf.value;
    const profile = card ? form.elements.reviewed_profile.value : form.elements.profile.value;
    const params = {csrf, profile, ttl: form.elements.ttl.value};
    if (card) params.mac = card.dataset.mac;
    box.textContent = 'Preparing review…';
    const plan = await send('/restart/review', params);
    if (plan.error) { box.textContent = plan.error; return; }
    const live = plan.mode === 'live';
    const list = node('ol', '');
    const jobs = [];
    for (const item of plan.items) {
      const row = node('li', [item.name, item.extension && 'Ext. ' + item.extension, item.mac, item.ip,
        item.error || item.switch + ' · Port ' + item.port].filter(Boolean).join(' · '));
      list.append(row);
      if (item.error) { row.className = 'failed'; continue; }
      const status = node('strong', '');
      row.append(status);
      jobs.push({item, status});
    }
    box.replaceChildren(node('strong', plan.profile + ' · ' + jobs.length + ' of ' + plan.items.length +
      ' mapped · ' + plan.window + ' each'), list);
    if (!jobs.length) return;
    box.append(node('p', live ?
      'Verify each direct port. Active calls will drop. Keep this tab open during the run. Review expires in five minutes.' :
      'Simulation only. No authorization or power change will be made.'));
    if (jobs.some(job => !job.item.verified)) box.append(node('p', 'UniFi certificate verification is disabled.'));
    const confirm = node('button', (live ? 'Arm & restart ' : 'Simulate ') + jobs.length +
      (jobs.length === 1 ? ' phone' : ' phones'));
    const cancel = node('button', 'Cancel');
    cancel.className = 'secondary';
    cancel.onclick = () => box.replaceChildren();
    box.append(confirm, cancel);
    confirm.onclick = async () => {
      if (busy) return;
      busy = true;
      cancel.remove();
      confirm.remove();
      const summary = node('p', 'Checking phones…');
      box.append(summary);
      let done = 0;
      try {
        for (const {item, status} of jobs) {
          status.textContent = ' · Checking…';
          const result = await send('/restart/confirm', {csrf, id:item.id, confirm:'yes'});
          status.textContent = ' · ' + (result.error || result.message);
          if (result.error) status.className = 'failed';
          summary.textContent = 'Processed ' + (++done) + ' of ' + jobs.length;
        }
        const macs = new Set(jobs.map(job => job.item.mac));
        await refresh([...document.querySelectorAll('.phone')].filter(el => macs.has(el.dataset.mac)));
      } catch (error) {
        summary.textContent += ' · Interrupted. Check history before retrying. Remaining phones were not submitted.';
      } finally { busy = false; }
    };
  }

  async function run(form, card, combined, submitter) {
    if (busy) return;
    busy = true;
    const output = (card || group).querySelector(combined ? '.review' : '.feedback');
    try {
      if (combined) return await review(form, card);
      const data = new FormData(form);
      if (submitter?.name) data.set(submitter.name, submitter.value);
      output.textContent = 'Saving…';
      const response = await fetch(form.action, {method:'POST', body:new URLSearchParams(data)});
      if (!response.ok) throw Error();
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const message = doc.querySelector('main > .notice')?.textContent;
      if (!message) throw Error();
      card.querySelector('.review')?.replaceChildren();
      await refresh([card]);
      card.querySelector('.feedback').textContent = message;
    } catch {
      (card || group).querySelector(combined ? '.review' : '.feedback').textContent =
        'Unable to verify the result. Refresh and check history before retrying.';
    } finally { busy = false; }
  }
  document.addEventListener('click', event => {
    if (event.target.matches('.combined')) {
      const card = event.target.closest('.phone');
      if (card.querySelector('[name="profile"]').value !== event.target.form.elements.reviewed_profile.value) {
        card.querySelector('.review').textContent = 'Save the new assignment before reviewing a restart.';
        return;
      }
      run(event.target.form, card, true);
    }
  });
  document.addEventListener('submit', event => {
    const form = event.target;
    const card = form.closest('.phone');
    if (busy) { event.preventDefault(); return; }
    if (form.matches('.group-plan') || (card && !form.action.includes('/unifi/'))) {
      event.preventDefault();
      run(form, card, !card, event.submitter);
    }
  });
  document.addEventListener('change', event => {
    if (busy) return;
    const scope = event.target.closest('.phone, #group');
    if (scope && event.target.matches('select')) scope.querySelector('.review')?.replaceChildren();
  });
})();
