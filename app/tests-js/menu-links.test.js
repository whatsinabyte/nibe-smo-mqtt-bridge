import { describe, it, expect, vi, afterEach } from 'vitest';
import { createCard } from './support/create-card.js';
import { allMetadataPayload, sampleMetadataEntry } from './support/fixtures.js';

const link = (menu, title, path) => ({ menu, title, path });

function seeded(links, { slug = 'nibe-menus', ids = [1, 2, 3] } = {}) {
  const { el, harness } = createCard();
  harness.publish(
    'nibe/browser/all_metadata',
    allMetadataPayload(ids.map((id) => sampleMetadataEntry({ id, title: `Point ${id}` })))
  );
  harness.publish('nibe/browser/menu_links', JSON.stringify({ slug, links }));
  el.updateTable();
  return { el, harness };
}

const tableButton = (el, id) =>
  el.shadowRoot.querySelector(`#entity-table-body button[data-action="menu"][data-id="${id}"]`);
const mobileButton = (el, id) =>
  el.shadowRoot.querySelector(`#mobile-cards-container button[data-action="menu"][data-id="${id}"]`);

afterEach(() => vi.restoreAllMocks());

describe('menu_links message', () => {
  it('subscribes to the retained topic', () => {
    const { harness } = createCard();
    expect(harness.subscriptions.some((s) => s.topic === 'nibe/browser/menu_links')).toBe(true);
  });

  it('keeps each point’s menus and the dashboard slug', () => {
    const { el } = seeded({ 1: [link('1.1', 'Temperature', 'menu-1')] });
    expect(el.menuSlug).toBe('nibe-menus');
    expect(el._menuLinksFor(1)).toEqual([link('1.1', 'Temperature', 'menu-1')]);
    expect(el._menuLinksFor(2)).toEqual([]);
  });

  it('drops a menu whose path could change the URL', () => {
    const { el } = seeded({
      1: [link('1', 'A', '../evil'), link('2', 'B', 'menu-2'), null, { menu: 3 }],
    });
    expect(el._menuLinksFor(1)).toEqual([link('2', 'B', 'menu-2')]);
  });

  it('drops everything when the slug could change the URL', () => {
    const { el } = seeded({ 1: [link('1', 'A', 'menu-1')] }, { slug: '//evil.example' });
    expect(el.menuLinks.size).toBe(0);
    expect(el.menuSlug).toBe('');
  });

  it('treats a point whose menus are not a list as having none', () => {
    const { el } = seeded({ 1: 'menu-1', 2: [link('2', 'B', 'menu-2')] });
    expect(el._menuLinksFor(1)).toEqual([]);
    expect(el._menuLinksFor(2)).toHaveLength(1);
  });

  it('fills a missing menu or title with empty text', () => {
    const { el } = seeded({ 1: [{ path: 'menu-1' }] });
    expect(el._menuLinksFor(1)).toEqual([link('', '', 'menu-1')]);
  });

  it('reads a payload that arrives as bytes', () => {
    const { el } = createCard();
    const bytes = new TextEncoder().encode(
      JSON.stringify({ slug: 'nibe-menus', links: { 1: [link('1', 'A', 'menu-1')] } })
    );
    el.handleMenuLinksMessage({ payload: bytes });
    expect(el._menuLinksFor(1)).toHaveLength(1);
  });

  it('an unreadable payload clears the links', () => {
    const { el, harness } = seeded({ 1: [link('1', 'A', 'menu-1')] });
    harness.publish('nibe/browser/menu_links', 'not json');
    expect(el.menuLinks.size).toBe(0);
    expect(el.menuSlug).toBe('');
  });

  it('a payload without links (any other mode) clears them, and the buttons go', () => {
    const { el, harness } = seeded({ 1: [link('1', 'A', 'menu-1')] });
    expect(tableButton(el, 1)).not.toBeNull();
    harness.publish('nibe/browser/menu_links', JSON.stringify({ slug: '', links: {} }));
    expect(tableButton(el, 1)).toBeNull();
    expect(mobileButton(el, 1)).toBeNull();
  });

  it('a payload that is only a bare slug has no links', () => {
    const { el, harness } = seeded({ 1: [link('1', 'A', 'menu-1')] });
    harness.publish('nibe/browser/menu_links', JSON.stringify({ slug: 'nibe-menus' }));
    expect(el.menuLinks.size).toBe(0);
  });
});

describe('Menu button', () => {
  it('shows only for points that are in a menu, in the table and on mobile', () => {
    const { el } = seeded({ 1: [link('1.1', 'Temperature', 'menu-1')] });
    expect(tableButton(el, 1)).not.toBeNull();
    expect(mobileButton(el, 1)).not.toBeNull();
    expect(tableButton(el, 2)).toBeNull();
    expect(mobileButton(el, 2)).toBeNull();
  });

  it('has no Details button next to it', () => {
    const { el } = seeded({ 1: [link('1.1', 'Temperature', 'menu-1')] });
    expect(el.shadowRoot.querySelector('button[data-action="details"]')).toBeNull();
  });

  it('names the menu in its tooltip when there is one', () => {
    const { el } = seeded({ 1: [link('1.1', 'Temperature', 'menu-1')] });
    expect(tableButton(el, 1).title).toBe('Open menu 1.1 Temperature');
    expect(tableButton(el, 1).textContent.trim()).toBe('Menu');
  });

  it('shows a choice marker when there are several menus', () => {
    const { el } = seeded({ 1: [link('1.1', 'A', 'menu-1'), link('1.3.4', 'B', 'menu-1')] });
    expect(tableButton(el, 1).textContent).toContain('▾');
    expect(tableButton(el, 1).title).toBe('Choose the menu to open');
  });

  it('with one menu, jumps straight there and leaves no modal open', () => {
    const { el } = seeded({ 1: [link('1.1', 'Temperature', 'menu-1-1')] });
    const push = vi.spyOn(window.history, 'pushState');
    const seen = vi.fn();
    window.addEventListener('location-changed', seen);
    tableButton(el, 1).click();
    window.removeEventListener('location-changed', seen);
    expect(push).toHaveBeenCalledWith(null, '', '/nibe-menus/menu-1-1');
    expect(seen).toHaveBeenCalledTimes(1);
    expect(el._openModalId).toBeNull();
  });

  it('on mobile it jumps too, without opening the details', () => {
    const { el } = seeded({ 1: [link('1.1', 'Temperature', 'menu-1-1')] });
    const push = vi.spyOn(window.history, 'pushState');
    const details = vi.spyOn(el, 'showEntityDetails');
    mobileButton(el, 1).click();
    expect(push).toHaveBeenCalledWith(null, '', '/nibe-menus/menu-1-1');
    expect(details).not.toHaveBeenCalled();
  });

  it('does not open the details when pressed in the table', () => {
    const { el } = seeded({ 1: [link('1.1', 'Temperature', 'menu-1-1')] });
    const details = vi.spyOn(el, 'showEntityDetails');
    tableButton(el, 1).click();
    expect(details).not.toHaveBeenCalled();
  });

  it('does nothing for a point that has no menu', () => {
    const { el } = seeded({});
    const push = vi.spyOn(window.history, 'pushState');
    el._openMenuLinks(2);
    expect(push).not.toHaveBeenCalled();
    expect(el._openModalId).toBeNull();
  });
});

describe('choosing between several menus', () => {
  const several = { 1: [link('1.1', 'Temperature', 'menu-1-1'), link('1.3.4', 'Zones', 'menu-1-3')] };

  it('opens a small list titled with the point, one link per menu', () => {
    const { el } = seeded(several);
    tableButton(el, 1).click();
    expect(el._openModalId).toBe('menu-modal');
    expect(el.shadowRoot.querySelector('#menu-modal .modal-title').textContent).toBe('Point 1');
    const links = [...el.shadowRoot.querySelectorAll('#menu-content a')];
    expect(links.map((a) => a.textContent.trim())).toEqual([
      'Menu 1.1 – Temperature',
      'Menu 1.3.4 – Zones',
    ]);
    expect(links[1].getAttribute('href')).toBe('/nibe-menus/menu-1-3');
  });

  it('a link jumps within Home Assistant and closes the list', () => {
    const { el } = seeded(several);
    tableButton(el, 1).click();
    const push = vi.spyOn(window.history, 'pushState');
    const click = new MouseEvent('click', { bubbles: true, cancelable: true });
    el.shadowRoot.querySelectorAll('#menu-content a')[1].dispatchEvent(click);
    expect(click.defaultPrevented).toBe(true);
    expect(push).toHaveBeenCalledWith(null, '', '/nibe-menus/menu-1-3');
    expect(el._openModalId).toBeNull();
    expect(el.shadowRoot.getElementById('menu-modal').classList.contains('show')).toBe(false);
  });

  it('the close button closes the list', () => {
    const { el } = seeded(several);
    tableButton(el, 1).click();
    el.shadowRoot.getElementById('close-menu').click();
    expect(el._openModalId).toBeNull();
  });

  it('escapes the menu titles', () => {
    const { el } = seeded({
      1: [link('1', '<img src=x onerror=alert(1)>', 'menu-1'), link('2', 'B', 'menu-2')],
    });
    tableButton(el, 1).click();
    const html = el.shadowRoot.getElementById('menu-content').innerHTML;
    expect(html).not.toContain('<img');
    expect(html).toContain('&lt;img');
  });

  it('falls back to a generic title when the point is not known', () => {
    const { el } = seeded(several);
    el._showMenuChoice(99999, several[1]);
    expect(el.shadowRoot.querySelector('#menu-modal .modal-title').textContent).toBe('Menus');
  });
});

describe('details modal “Found in”', () => {
  it('lists the menus as links that jump', () => {
    const { el } = seeded({ 1: [link('1.1', 'Temperature', 'menu-1-1'), link('1.3.4', 'Zones', 'menu-1-3')] });
    el.showEntityDetails(1);
    const links = [...el.shadowRoot.querySelectorAll('#details-content a[data-menu-path]')];
    expect(links.map((a) => a.dataset.menuPath)).toEqual(['menu-1-1', 'menu-1-3']);
    const push = vi.spyOn(window.history, 'pushState');
    links[0].click();
    expect(push).toHaveBeenCalledWith(null, '', '/nibe-menus/menu-1-1');
    expect(el._openModalId).toBeNull();
  });

  it('is left out for a point in no menu', () => {
    const { el } = seeded({});
    el.showEntityDetails(1);
    expect(el.shadowRoot.getElementById('details-content').textContent).not.toContain('Found in');
  });
});

describe('clicks that are not on a menu link', () => {
  it('are left alone', () => {
    const { el } = seeded({ 1: [link('1.1', 'Temperature', 'menu-1-1')] });
    const push = vi.spyOn(window.history, 'pushState');
    const click = new MouseEvent('click', { bubbles: true, cancelable: true });
    el.shadowRoot.getElementById('select-all').dispatchEvent(click);
    expect(push).not.toHaveBeenCalled();
  });
});

describe('registering the menu-link click handler', () => {
  it('navigates once however often the config is re-applied', () => {
    const { el } = seeded({ 1: [link('1.1', 'A', 'menu-1'), link('1.3.4', 'B', 'menu-2')] });
    el.setConfig({ ...el.config });
    el.setConfig({ ...el.config });
    el.showEntityDetails(1);
    const push = vi.spyOn(window.history, 'pushState');
    el.shadowRoot.querySelector('#details-content a[data-menu-path]').click();
    expect(push).toHaveBeenCalledTimes(1);
  });
});

describe('point keys of the menu_links message', () => {
  it('ignores a key that is not a whole number', () => {
    const { el } = seeded({
      abc: [link('1', 'A', 'menu-1')],
      '': [link('2', 'B', 'menu-2')],
      '1.5': [link('3', 'C', 'menu-3')],
      7: [link('4', 'D', 'menu-4')],
    });
    expect([...el.menuLinks.keys()]).toEqual([7]);
  });
});
