"""Navigation discovery, preferences, responsive layout and no-JS fallback."""
import os, subprocess, sys, tempfile, time
from pathlib import Path
import httpx
from playwright.sync_api import sync_playwright, expect
BASE='http://127.0.0.1:8766'
OUTPUT=Path('/tmp/takt-navigation-controls');OUTPUT.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(prefix='takt-navigation-') as root:
    env={**os.environ,'DATA_DIR':root+'/data','RECORDINGS_DIR':root+'/recordings','CADDY_CONF_DIR':root+'/caddy','PORTAL_ROOMS_FILE':root+'/rooms.json','PORTAL_CHAT_DIR':root+'/chat'}
    with open(OUTPUT/'server.log','w') as log:
        server=subprocess.Popen([sys.executable,'-m','uvicorn','navigation_controls_app:app','--app-dir','tests/browser','--host','127.0.0.1','--port','8766','--lifespan','off'],env=env,stdout=log,stderr=subprocess.STDOUT)
        try:
            for _ in range(80):
                try:
                    if httpx.get(BASE+'/login',trust_env=False).status_code==200:break
                except httpx.HTTPError:pass
                time.sleep(.25)
            else:raise AssertionError((OUTPUT/'server.log').read_text())
            with sync_playwright() as pw:
                executable=os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH')
                browser=pw.chromium.launch(**({'executable_path': executable} if executable else {}))
                ctx=browser.new_context(viewport={'width':1440,'height':1000})
                p=ctx.new_page();errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
                p.goto(BASE+'/login');p.get_by_label('E-Mail',exact=True).fill('planner@example.org');p.get_by_label('Passwort',exact=True).fill('browser-test-password');p.get_by_role('button',name='Anmelden',exact=True).click()
                p.set_viewport_size({'width':360,'height':900})
                for route, heading, menu_label, link_label in [
                    ('/kalender', 'Kalender', 'Kalenderoptionen', 'Gerät verbinden'),
                    ('/seminare', 'Seminare & Lehrgänge', 'Seminarplanung', 'Seminar importieren'),
                    ('/urlaub', 'Urlaub', None, None),
                    ('/kalender/geburtstage', 'Geburtstage', None, None),
                ]:
                    assert p.goto(BASE+route).status==200,route
                    head=p.locator('main header.workspace-head')
                    expect(head.get_by_role('heading',name=heading,exact=True)).to_be_visible()
                    if menu_label:
                        control=head.locator('summary').filter(has_text=menu_label)
                        assert control.bounding_box()['height']>=44
                        control.press('Enter')
                        expect(head.get_by_role('link',name=link_label,exact=True)).to_be_visible()
                    assert p.evaluate('document.documentElement.scrollWidth<=innerWidth'),route
                p.set_viewport_size({'width':1440,'height':1000})
                samples=[]
                pages=[('/forms','Formularstatus'),('/umfragen','Umfragestatus'),('/seminare','Seminarübersichten'),('/resources','Ressourcen'),('/maps','Kartenansicht'),('/umlaeufe','Umlaufansichten'),('/dms','Ablagestatus')]
                for index,(route,label) in enumerate(pages):
                    assert p.goto(BASE+route).status==200,route
                    nav=p.get_by_label(label,exact=True)
                    expect(nav).to_have_class(__import__('re').compile(r'ds-nav'))
                    selected=nav.locator('a[aria-current="page"],a.active').first
                    expect(selected).to_be_visible()
                    style=selected.evaluate("e=>{const s=getComputedStyle(e);return {height:s.minHeight,radius:s.borderRadius,color:s.color,background:s.backgroundColor,weight:s.fontWeight}}")
                    samples.append((route,style))
                    selected.focus()
                    assert selected.evaluate("e=>getComputedStyle(e).outlineStyle")!='none'
                    p.screenshot(path=str(OUTPUT/(str(index)+'-desktop.png')),full_page=True)
                    for width in [360,768]:
                        p.set_viewport_size({'width':width,'height':900});p.emulate_media(color_scheme='dark')
                        assert p.evaluate('document.documentElement.scrollWidth<=innerWidth'),route
                        assert nav.locator('a').first.bounding_box()['height']>=44,route
                    p.screenshot(path=str(OUTPUT/(str(index)+'-mobile-dark.png')),full_page=True)
                    p.set_viewport_size({'width':1440,'height':1000});p.emulate_media(color_scheme='light')
                assert all(style==samples[0][1] for _,style in samples),samples
                # Server-side active state survives reload and has no JavaScript dependency.
                p.goto(BASE+'/seminare?tab=mine&period=past')
                expect(p.get_by_label('Buchungshistorie').locator('[aria-current="page"]')).to_have_text('Vergangen / beendet')
                p.goto(BASE+'/resources')
                expect(p.get_by_label('Modulnavigation',exact=True)).to_have_count(0)
                expect(p.get_by_role('status').filter(has_text='1 Ressource')).to_have_text('1 Ressource')
                search=p.get_by_role('searchbox',name='Name, Art oder Ort')
                search.fill('gibt es nicht')
                search.press('Enter')
                expect(search).to_be_visible()
                expect(search).to_have_value('gibt es nicht')
                expect(p.get_by_role('heading',name='Keine passenden Ressourcen')).to_be_visible()
                reset=p.get_by_role('link',name='Suche zurücksetzen',exact=True)
                expect(reset).to_have_count(1)
                reset.click()
                expect(p.get_by_role('link',name='Navigationsraum',exact=True)).to_be_visible()
                p.goto(BASE+'/umlaeufe?tab=board&q=unbekannt')
                expect(p.locator('details.ds-filter-bar')).to_have_attribute('open','')
                expect(p.locator('details.ds-filter-bar input[name=q]')).to_have_value('unbekannt')
                p.goto(BASE+'/resources/1/edit')
                tab=p.get_by_role('tab',name='Zeiten & Regeln',exact=True);tab.click()
                expect(tab).to_have_attribute('aria-selected','true')
                expect(p.locator('#zeiten')).to_be_visible()
                tab.press('ArrowRight')
                expect(p.get_by_role('tab',name='Räume & Preise',exact=True)).to_have_attribute('aria-selected','true')
                p.goto(BASE+'/seminare/1/participants')
                expect(p.get_by_label('Seminarbereiche').locator('[aria-current="page"]')).to_have_text('Teilnehmer & Durchführung')
                p.goto(BASE+'/seminare/1/organisation')
                expect(p.get_by_label('Seminarbereiche').locator('[aria-current="page"]')).to_have_text('Organisation & Vorlagen')
                # Normal pages should never request table or color-picker dependencies.
                for route in ['/', '/tasks', '/resources?ansicht=karten']:
                    p.goto(BASE+route)
                    assert not p.evaluate(r"performance.getEntriesByType('resource').some(e => /vendor\/(datatables|coloris)\//.test(e.name))"), route
                p.goto(BASE+'/resources?ansicht=tabelle')
                table=p.locator('.dt-container')
                expect(table.get_by_role('row',name=__import__('re').compile('Navigationsraum'))).to_be_visible()
                table.get_by_placeholder('Suchen …').fill('nicht vorhanden')
                expect(table.get_by_text('Keine passenden Einträge gefunden')).to_be_visible()
                p.goto(BASE+'/admin/design')
                expect(p.locator('#pc').locator('..')).to_have_class(__import__('re').compile(r'\bclr-field\b'))
                p.locator('#pc').click()
                expect(p.locator('#clr-picker')).to_be_visible()
                # A normal navigation should reuse the common public CSS,
                # not send conditional requests for each unchanged stylesheet.
                warm=browser.new_context()
                try:
                    first=warm.new_page()
                    first.goto(BASE+'/login')
                    cached_urls = first.evaluate(r"""() => performance.getEntriesByType('resource')
                        .filter(e => /\/static\/(app|design-system|navigation)\.css\?v=/.test(e.name))
                        .map(e => e.name)""")
                    assert len(cached_urls)==3,cached_urls
                    first.get_by_label('E-Mail',exact=True).fill('planner@example.org')
                    first.get_by_label('Passwort',exact=True).fill('browser-test-password')
                    first.get_by_role('button',name='Anmelden',exact=True).click()
                    first.goto(BASE+'/resources')
                    entries = first.evaluate("urls => performance.getEntriesByType('resource').filter(e => urls.includes(e.name)).map(e => [e.name,e.transferSize,e.decodedBodySize])", cached_urls)
                    assert len(entries)==3 and all(size==0 and body>0 for _,size,body in entries),entries
                finally:
                    warm.close()
                assert not errors,errors
                ctx.close();browser.close()
        finally:
            server.terminate();server.wait(timeout=10)
print('Navigation controls passed: common geometry, active states, focus, mobile, Bootstrap tabs and seminar subpages.')
