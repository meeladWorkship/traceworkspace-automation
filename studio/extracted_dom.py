"""Bounded, visible DOM evidence for the extracted information report."""

import asyncio

from playwright.async_api import Error, Locator

STRUCTURE = r"""roots => {
    const privateRegion = '[data-private],[data-sensitive],[contenteditable]';
    const context = 'nav,[role=navigation],header,footer,form,[role=form]';
    const heading = 'h1,h2,h3,h4,h5,h6,[role=heading]';
    const clean = value => (value || '').replace(/\s+/g, ' ').trim();
    const visible = node => {
        if (node.closest(privateRegion + ',[aria-hidden=true],[inert]') || !node.getClientRects().length) return false;
        return typeof node.checkVisibility === 'function'
            ? node.checkVisibility({opacityProperty: true, visibilityProperty: true})
            : getComputedStyle(node).visibility === 'visible';
    };
    const nodes = selector => [...new Set(roots.flatMap(root => [
        ...(root.matches(selector) ? [root] : []), ...root.querySelectorAll(selector)
    ]))].filter(visible);
    const snippet = (node, limit = 420) => clean(node.innerText).slice(0, limit);
    const groups = [];
    const stack = [];
    const within = (node, container) => !container || container.contains(node);
    let truncated = false;
    for (const node of nodes(heading + ',p,li')) {
        if (node.closest(context) || node.closest('label,button,[role=option]')) continue;
        if (node.matches(heading)) {
            if (groups.length === 65) { truncated = true; break; }
            const title = snippet(node, 160);
            if (!title) continue;
            const level = Number(node.getAttribute('aria-level') || node.tagName.slice(1)) || 2;
            const container = node.closest('section,article,[role=region]');
            while (stack.length && (stack.at(-1).level >= level || !within(node, stack.at(-1).container))) stack.pop();
            const parent = stack.at(-1)?.entry.title || '';
            const industries = container && /\bindustr(?:y|ies)\b/i.test(title) ?
                [...container.querySelectorAll('li,span')].filter(child => visible(child) &&
                    !child.closest(heading) && !child.querySelector('li,span') && snippet(child).length <= 50)
                    .map(child => snippet(child, 50)).filter(Boolean).slice(0, 20) : [];
            const label = [...node.parentElement.querySelectorAll('span,small')].find(candidate =>
                node.compareDocumentPosition(candidate) & Node.DOCUMENT_POSITION_PRECEDING &&
                /^(features?|benefits|pricing|offers?|products?|services)$/i.test(snippet(candidate, 32)) && visible(candidate));
            const detailItems = label ? [...node.parentElement.querySelectorAll('span')].filter(candidate =>
                node.compareDocumentPosition(candidate) & Node.DOCUMENT_POSITION_FOLLOWING &&
                !candidate.closest(heading + ',p,button,a') && !candidate.querySelector('span') &&
                visible(candidate) && snippet(candidate).length <= 90).map(candidate => snippet(candidate, 90)).filter(Boolean)
                .slice(0, 8) : [];
            const entry = {title, level, parent, descriptions: [], industries, detailItems,
                sectionLabel: label ? snippet(label, 32) : "", tabPanel: !!node.closest('[role=tabpanel]')};
            groups.push(entry);
            stack.push({level, entry, container});
        } else if (stack.length && within(node, stack.at(-1).container)) {
            if (node.matches('li') && node.querySelector('p,li')) continue;
            const descriptions = stack.at(-1).entry.descriptions;
            const text = clean(node.innerText);
            if (!text || descriptions.includes(text)) continue;
            if (descriptions.length >= 5 || text.length > 420) truncated = true;
            if (descriptions.length < 5) descriptions.push(text.slice(0, 420));
        }
    }
    const navigation = nodes('nav a[href],[role=navigation] a[href],header a[href],footer a[href],nav button,[role=navigation] button')
        .map(node => [snippet(node, 100) || clean(node.getAttribute('aria-label')).slice(0, 100), node.href || ''])
        .filter(([label, url]) => label && (!url || /^https?:/i.test(url)));
    const forms = nodes('form,[role=form]').map(form => {
        const labelText = label => {
            const copy = label.cloneNode(true);
            copy.querySelectorAll('input,select,textarea,button,[role=combobox],[role=option]').forEach(node => node.remove());
            return clean(copy.textContent);
        };
        const fields = [...form.querySelectorAll('legend,label,input,select,textarea,[role=combobox],[role=radiogroup]')]
            .filter(node => visible(node) && !node.matches('[type=hidden],[type=submit],[type=button]'))
            .map(node => {
                const control = node.control || node;
                if (control.matches('[type=radio]')) {
                    const group = control.closest('fieldset,[role=radiogroup]');
                    const caption = group?.querySelector('legend') || node.closest('label')?.parentElement.previousElementSibling;
                    return clean(group?.getAttribute('aria-label') || caption?.textContent);
                }
                if (node.matches('label,legend')) return labelText(node);
                return clean(node.getAttribute('aria-label') ||
                    (node.getAttribute('aria-labelledby') || '').split(/\s+/).map(id =>
                        id ? document.getElementById(id)?.textContent : '').join(' ').trim() ||
                    Array.from(node.labels || []).filter(visible).map(labelText).join(' ') ||
                    node.getAttribute('placeholder'));
            }).filter(Boolean).map(text => text.slice(0, 120));
        const title = clean(form.getAttribute('aria-label') || snippet(form.querySelector(heading) || {innerText: ''}, 120));
        if (fields.length > 30) truncated = true;
        return {title, fields: [...new Set(fields)].slice(0, 30)};
    }).filter(form => form.fields.length);
    const keyFor = label => {
        const value = String(label || '').toLowerCase().replace(/\s+/g, ' ').trim();
        if (/\b(?:price|cost|amount)\b/.test(value)) return 'price';
        if (/\b(?:availability|stock|status)\b/.test(value)) return 'availability';
        if (/\b(?:author|byline|writer|written by)\b/.test(value)) return 'author';
        if (/\b(?:tags?|categories|category)\b/.test(value)) return 'tags';
        if (/\b(?:description|summary|details)\b/.test(value)) return 'description';
        if (/\b(?:label)\b/.test(value)) return 'label';
        if (/\b(?:url|href|link)\b/.test(value)) return 'url';
        if (/\b(?:quote|quotation)\b/.test(value)) return 'quote';
        if (/\b(?:name|title|product|book|item|article|headline)\b/.test(value)) return 'name';
        return value.replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 40);
    };
    const recordFrom = node => {
        if (!node || !visible(node)) return null;
        const text = clean(node.innerText);
        if (!text || text.length < 3) return null;
        const record = {fields: {}};
        const assign = (key, value) => {
            if (!key || value == null) return;
            const cleaned = clean(String(value)).slice(0, 420);
            if (cleaned && !record[key]) record[key] = cleaned;
        };
        const lines = node.innerText.split(/\n+/).map(clean).filter(Boolean);
        for (const line of lines) {
            const pair = line.match(/^([A-Za-z][A-Za-z0-9 _/-]{0,40})\s*[:=]\s*(.+)$/);
            if (!pair) continue;
            const label = clean(pair[1]);
            const value = clean(pair[2]);
            if (!label || !value) continue;
            if (Object.keys(record.fields).length < 20) record.fields[label.slice(0, 60)] = value.slice(0, 300);
            const key = keyFor(label);
            if (key === 'name') record.name = value.slice(0, 300);
            else if (key) assign(key, value);
        }
        if (!record.name) {
            const headingNode = node.querySelector(heading + ',strong');
            if (headingNode && visible(headingNode)) assign('name', clean(headingNode.innerText));
        }
        if (!record.name) {
            const titleLink = [...node.querySelectorAll('a[href]')].find(link => visible(link) && clean(link.innerText));
            if (titleLink) assign('name', titleLink.innerText);
        }
        if (!record.price) {
            const price = [...node.querySelectorAll('[class*="price" i]')].find(visible);
            if (price) assign('price', price.innerText);
            else {
                const match = text.match(/(?:[$€£¥]\s?\d[\d.,]*|\b\d[\d.,]*\s?(?:USD|EUR|GBP))\b/i);
                if (match) assign('price', match[0]);
            }
        }
        if (!record.availability) {
            const stock = [...node.querySelectorAll('[class*="stock" i],[class*="availab" i],[class*="status" i]')].find(visible);
            if (stock && clean(stock.innerText)) assign('availability', stock.innerText);
            else {
                const match = text.match(/\b(?:in stock|out of stock|currently available|available|unavailable|sold out)\b/i);
                if (match) assign('availability', match[0]);
            }
        }
        if (!record.author) {
            const byline = lines.find(line => /^by\s+/i.test(line));
            if (byline) record.author = clean(byline.replace(/^by\s+/i, '')).slice(0, 200);
            else {
                const authorNode = [...node.querySelectorAll('[class*="author" i],cite,small')].find(author =>
                    visible(author) && clean(author.innerText) && !author.closest('a[href]'));
                if (authorNode) assign('author', authorNode.innerText);
            }
        }
        if (!record.tags) {
            const tagNodes = [...node.querySelectorAll('a,button,span,li')].filter(tag =>
                visible(tag) && !tag.closest(heading) && /\b(?:tag|tags|category|categories)\b/i.test(
                    (typeof tag.className === 'string' ? tag.className : '') + ' ' +
                    (tag.getAttribute && tag.getAttribute('rel') || '')));
            const values = [...new Set(tagNodes.map(tag => clean(tag.innerText)).filter(Boolean))].slice(0, 12);
            if (values.length) record.tags = values;
        }
        if (!record.quote) {
            const block = [...node.querySelectorAll('blockquote,[class*="quote" i] p')].find(visible);
            if (block && clean(block.innerText) && clean(block.innerText) !== clean(node.innerText)) {
                assign('quote', block.innerText);
            } else if (node.localName === 'blockquote' || /quote/i.test(typeof node.className === 'string' ? node.className : '')) {
                const first = lines.find(line => !/^by\s+/i.test(line) && line.length > 20);
                if (first) record.quote = first.slice(0, 420);
            }
        }
        if (!record.description) {
            const paragraph = [...node.querySelectorAll('p')].find(p => visible(p) && clean(p.innerText).length > 24 &&
                clean(p.innerText) !== record.name && !/^[^:]{1,40}:/.test(clean(p.innerText)));
            if (paragraph) assign('description', paragraph.innerText);
        }
        const link = [...node.querySelectorAll('a[href]')].find(link => visible(link) &&
            (clean(link.innerText) === record.name || clean(link.getAttribute('title')) === record.name ||
             (link.closest(heading) && node.contains(link.closest(heading)))));
        if (link) {
            if (/^https?:/i.test(link.href)) assign('url', link.href.slice(0, 500));
            if (!record.label) assign('label', link.innerText.slice(0, 200));
        }
        const meaningful = Object.values(record).some(value => typeof value === 'string' && value.trim()) ||
            record.tags || Object.keys(record.fields).length;
        if (!meaningful) return null;
        const fingerprint = JSON.stringify([record.name, record.price, record.availability,
            record.author, record.quote, record.url, text.slice(0, 100)]);
        return {record, fingerprint, textLength: text.length};
    };
    const recordSelector = 'article,li,tr,blockquote,[role=listitem],[class*="product" i],' +
        '[class*="quote" i],[class*="card" i],[class*="item" i],[class*="result" i],' +
        '[class*="record" i],[class*="entry" i],[class*="listing" i],[data-item]';
    let records = [];
    const seenRecords = new Set();
    const acceptedNodes = [];
    const recordCandidates = nodes(recordSelector).filter(node =>
        !node.closest(context + ',[aria-hidden=true],[inert]') && clean(node.innerText).length <= 1600);
    for (const node of recordCandidates) {
        const parsed = recordFrom(node);
        if (!parsed || seenRecords.has(parsed.fingerprint)) continue;
        if (acceptedNodes.some(parent => parent.node.contains(node) &&
            ((parsed.record.quote && parent.record.quote === parsed.record.quote) ||
             (parsed.record.name && parent.record.name === parsed.record.name)))) continue;
        seenRecords.add(parsed.fingerprint);
        acceptedNodes.push({node, record: parsed.record});
        records.push(parsed.record);
        if (records.length >= 20) { truncated = true; break; }
    }
    if (!records.length) {
        const fallbackRoot = roots.find(visible) || roots[0];
        if (fallbackRoot) {
            const parsed = recordFrom(fallbackRoot);
            if (parsed && (Object.keys(parsed.record.fields).length || parsed.record.price ||
                    parsed.record.availability || parsed.record.quote)) records = [parsed.record];
        }
    }
    return {groups, navigation: navigation.slice(0, 60), forms: forms.slice(0, 8),
        records: records.slice(0, 20), source: {url: location.href, title: document.title.slice(0, 200)},
        truncated: truncated || navigation.length > 60 || forms.length > 8 || records.length >= 20};
}"""


async def collect_structure(locator):
    """Keep successful text extraction usable if the optional DOM snapshot fails."""
    if isinstance(locator, Locator):
        try:
            async with asyncio.timeout(1):
                return await locator.evaluate_all(STRUCTURE)
        except (Error, TimeoutError):
            pass
    return None
