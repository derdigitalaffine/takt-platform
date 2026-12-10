"""Real-browser task flows and responsive/theme screenshots, run by the browser CI job."""
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import httpx
from playwright.sync_api import expect, sync_playwright

BASE='http://127.0.0.1:8765'
OUTPUT=Path('browser-artifacts')
OUTPUT.mkdir(exist_ok=True)


def no_horizontal_scroll(page):
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'), 'Page overflows horizontally'


def capture(page,name):
    page.screenshot(path=str(OUTPUT/(name+'.png')),full_page=True,animations='disabled')


def exercise(page):
    errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    page.goto(BASE+'/login')
    page.get_by_label('E-Mail',exact=True).fill('browser@example.org')
    page.get_by_label('Passwort',exact=True).fill('browser-test-password')
    page.get_by_role('button',name='Anmelden',exact=True).click()
    expect(page).not_to_have_url(re.compile('/login'))
    page.goto(BASE+'/')
    expect(page.locator('.dashboard-page #dash-title')).to_be_visible()
    expect(page.locator('.dashboard-page > header.workspace-head')).to_be_visible()
    assert page.locator('.workspace-head').evaluate("el => getComputedStyle(el).backgroundImage === 'none'")
    assert page.locator('.workspace-head').bounding_box()['height'] < 160
    assert page.locator('.dash-intro-metrics').evaluate("el => !document.querySelector('.workspace-head').contains(el)")

    expect(page.locator('.dash-intro-metrics')).to_be_visible()
    expect(page.locator('#dash-tiles .dash-module-card').first).to_be_visible()
    no_horizontal_scroll(page)
    capture(page, 'dashboard-desktop')
    page.locator('#dash-edit').click()
    expect(page.locator('#dash-edit')).to_have_attribute('aria-pressed', 'true')
    expect(page.locator('#dash-tiles')).to_have_class(re.compile('dash-editing'))
    page.locator('#dash-edit').click()
    expect(page.locator('#dash-edit')).to_have_attribute('aria-pressed', 'false')
    page.set_viewport_size({'width':390,'height':844})
    no_horizontal_scroll(page)
    capture(page, 'dashboard-mobile-light')
    page.emulate_media(color_scheme='dark')
    no_horizontal_scroll(page)
    capture(page, 'dashboard-mobile-dark')
    page.emulate_media(color_scheme='light')
    page.set_viewport_size({'width':1440,'height':1000})
    page.goto(BASE+'/tasks?view=list')
    expect(page.get_by_role('heading',name='Meine Aufgaben',exact=True)).to_be_visible()
    expect(page.locator('.task-page > .workspace-head')).to_be_visible()
    assert page.locator('.workspace-head').evaluate("el => getComputedStyle(el).backgroundImage === 'none'")
    assert page.locator('.workspace-head').bounding_box()['height'] < 185

    expect(page.get_by_role('searchbox', name='Aufgaben suchen')).to_be_visible()
    expect(page.locator('#capture-text')).to_be_hidden()
    expect(page.get_by_role('region', name=re.compile('^Überfällig')).get_by_role('link', name='Präsentation vorbereiten')).to_be_visible()
    expect(page.locator('.task-priority').get_by_text('Dringend', exact=True)).to_be_visible()
    expect(page.get_by_role('button', name='Erledigen: Checkliste erst abschließen')).to_have_count(0)
    assert page.locator('.task-page .btn-primary:visible').count()==1
    no_horizontal_scroll(page)
    capture(page,'tasks-desktop')
    page.set_viewport_size({'width':390,'height':844})
    no_horizontal_scroll(page)
    # Check what actually fits on screen: font/layout variation need not
    # satisfy a hard-coded vertical coordinate after a viewport resize.
    overdue = page.get_by_role('region', name=re.compile('^Überfällig'))
    expect(overdue.get_by_role('heading', name=re.compile('^Überfällig'))).to_be_in_viewport()
    expect(overdue.get_by_role('link', name='Präsentation vorbereiten')).to_be_in_viewport()
    capture(page,'tasks-mobile')
    page.emulate_media(color_scheme='dark')
    expect(page.locator('html')).to_have_attribute('data-bs-theme','dark')
    no_horizontal_scroll(page)
    capture(page,'tasks-mobile-dark')
    page.emulate_media(color_scheme='light')
    expect(page.locator('html')).to_have_attribute('data-bs-theme','light')
    page.set_viewport_size({'width':1440,'height':1000})
    page.locator('#waiting > summary').click()
    blocker = page.locator('.task-work-row').filter(has_text='Ergebnis veröffentlichen')
    expect(blocker.get_by_text('Wartet auf Vorgänger:',exact=True)).to_be_visible()
    expect(blocker.get_by_role('link', name='Vorlage vorbereiten',exact=True)).to_be_visible()
    page.get_by_role('link', name='Freigaben prüfen (1)',exact=True).click()
    expect(page).to_have_url(re.compile(r'perspective=review'))
    approval = page.get_by_role('button', name='Freigeben: Entwurf freigeben')
    expect(approval).to_be_visible()
    expect(page.get_by_role('link', name='Präsentation vorbereiten',exact=True)).to_have_count(0)
    approval.click()
    expect(page.locator('.alert').filter(has_text='„Entwurf freigeben“ erledigt.')).to_be_visible()
    expect(approval).to_have_count(0)
    page.goto(BASE+'/tasks?view=list')
    check_row = page.locator('.task-work-row').filter(has_text='Checkliste erst abschließen')
    expect(check_row.get_by_text('0 von 1 erledigt',exact=True)).to_be_visible()
    check_row.get_by_role('link', name='Checkliste öffnen',exact=True).click()
    expect(page).to_have_url(re.compile(r'#checks-title$'))
    expect(page.get_by_role('heading',name='Checkliste · 0 / 1',exact=True)).to_be_visible()
    page.goto(BASE+'/tasks?view=list')
    # Set a deadline and time without opening the task details.
    planning = page.locator('.task-work-row').filter(has_text='Checkliste erst abschließen')
    planning.get_by_label('Frist ändern: Checkliste erst abschließen', exact=True).press('Enter')
    new_deadline = datetime.now(ZoneInfo('Europe/Berlin')).date()+timedelta(days=5)
    planning.get_by_label('Fällig am',exact=True).fill(new_deadline.strftime('%d.%m.%Y'))
    planning.get_by_label('Uhrzeit (optional)',exact=True).fill('09:45')
    planning.get_by_role('button',name='Frist speichern',exact=True).click()
    expect(page.locator('.alert').filter(has_text='Frist geändert')).to_be_visible()
    expect(planning.locator('time')).to_contain_text(new_deadline.strftime('%d.%m.%Y')+' · 09:45')
    calendar_url=BASE+'/tasks?view=calendar&period=week&date='+new_deadline.isoformat()
    page.goto(calendar_url)
    event = page.locator('.task-calendar-entry').filter(has_text='Checkliste erst abschließen')
    expect(event.locator('time')).to_have_text('09:45 Uhr')
    neighbor = new_deadline + timedelta(days=-1 if new_deadline.weekday()==6 else 1)
    target = page.locator(f'[data-task-date="{neighbor.isoformat()}"]')
    event.get_by_role('link', name=re.compile('^Checkliste erst abschließen')).drag_to(target)
    expect(page.locator('.alert').filter(has_text='Frist geändert')).to_be_visible()
    expect(target.locator('.task-calendar-entry time').filter(has_text='09:45 Uhr')).to_be_visible()
    event.get_by_label('Frist ändern: Checkliste erst abschließen',exact=True).click()
    no_horizontal_scroll(page)
    capture(page,'tasks-deadline-calendar')
    event.get_by_role('button',name='Frist entfernen',exact=True).click()
    expect(page).to_have_url(calendar_url)
    expect(page.locator('.alert').filter(has_text='Frist entfernt')).to_be_visible()
    expect(page.locator('.task-calendar-panel details').get_by_role('link', name='Checkliste erst abschließen')).to_be_visible()
    page.goto(BASE+'/tasks?view=list')
    page.get_by_role('searchbox', name='Aufgaben suchen').fill('Präsentation')
    page.get_by_role('button',name='Suchen',exact=True).click()
    expect(page.get_by_role('link', name='Teilnehmerliste prüfen',exact=True)).to_have_count(0)
    page.get_by_role('button', name='Erledigen: Präsentation vorbereiten').click()
    expect(page.locator('.alert').filter(has_text='„Präsentation vorbereiten“ erledigt.')).to_be_visible()
    expect(page.get_by_role('searchbox', name='Aufgaben suchen')).to_have_value('Präsentation')
    expect(page.get_by_text('Keine passenden Aufgaben',exact=True)).to_be_visible()
    page.goto(BASE+'/tasks?view=list')
    page.get_by_role('button', name='Zur Freigabe einreichen: Teilnehmerliste prüfen').click()
    expect(page.locator('.alert').filter(has_text='„Teilnehmerliste prüfen“ zur Freigabe eingereicht.')).to_be_visible()
    page.goto(BASE+'/tasks?view=list')

    page.get_by_role('link',name='Mit Formular anlegen',exact=True).click()
    title='Aufgabe aus dem Formular'
    expect(page.locator('#task-title')).to_be_focused()
    page.keyboard.type(title)
    page.keyboard.press('Tab')
    # The shared search picker is the keyboard focus target; the original
    # select remains in the form as an accessible submission source.
    expect(page.locator('.task-page .pp-person-control input')).to_be_focused()
    page.locator('#task-description').fill('Beschreibung und Unterlagen vor dem ersten Speichern prüfen.')
    page.locator('#task-date-display').fill((datetime.now(ZoneInfo('Europe/Berlin')).date()+timedelta(days=3)).strftime('%d.%m.%Y'))
    page.locator('#task-date-display').press('Tab')
    page.locator('#task-checklist').fill('Unterlagen sammeln\nZahlen prüfen')
    page.locator('#task-initial-files').set_input_files([
        {'name':'Unterlagen.txt','mimeType':'text/plain','buffer':b'Unterlagen fuer den Browser-Test'},
        {'name':'Notizen.txt','mimeType':'text/plain','buffer':b'Notizen'}])
    expect(page.locator('#task-file-feedback')).to_contain_text('2 Dateien ausgewählt')
    capture(page,'task-form-desktop')
    page.set_viewport_size({'width':390,'height':844})
    no_horizontal_scroll(page)
    capture(page,'task-form-mobile-light')
    page.emulate_media(color_scheme='dark')
    expect(page.locator('html')).to_have_attribute('data-bs-theme','dark')
    capture(page,'task-form-mobile-dark')
    page.emulate_media(color_scheme='light')
    page.get_by_role('button',name='Aufgabe anlegen',exact=True).click()
    expect(page).to_have_url(re.compile(r'/tasks\?view=list$'))
    expect(page.locator('.alert').filter(has_text=title)).to_be_visible()
    no_horizontal_scroll(page)
    page.get_by_role('link',name=title,exact=True).click()
    task_id=re.search(r'/aufgaben/(\d+)',page.url).group(1)
    expect(page.get_by_text('Unterlagen sammeln',exact=True)).to_be_visible()
    expect(page.get_by_text('Zahlen prüfen',exact=True)).to_be_visible()
    expect(page.get_by_role('link',name='Notizen.txt',exact=True)).to_be_visible()
    with page.expect_download() as downloaded:
        page.get_by_role('link',name='Unterlagen.txt',exact=True).click()
    assert Path(downloaded.value.path()).read_bytes()==b'Unterlagen fuer den Browser-Test'
    capture(page,'task-detail-mobile')

    page.set_viewport_size({'width':1440,'height':1000})
    page.goto(BASE+'/tasks?view=board')
    expect(page).to_have_url(re.compile(r'/tasks\?view=list$'))
    expect(page.get_by_role('link',name='Aufgabenboards öffnen',exact=True)).to_be_visible()
    expect(page.locator('[data-task-column]')).to_have_count(0)
    page.goto(BASE+'/tasks?view=calendar&period=week')
    expect(page.get_by_role('group',name='Kalenderdarstellung',exact=True)).to_be_visible()
    no_horizontal_scroll(page)
    capture(page,'task-calendar-mobile')
    page.goto(BASE+'/tasks?view=timeline')
    expect(page.locator('.task-timeline li').first).to_be_visible()
    expect(page.locator('.task-calendar-panel')).to_have_count(0)
    no_horizontal_scroll(page)

    page.goto(BASE+'/tasks?view=list')
    page.get_by_text('Schnell erfassen', exact=True).click()
    page.locator('#capture-text').fill('Schnell erfasst bis morgen')
    page.locator('#capture-text').press('Enter')
    expect(page.get_by_role('heading',name='Kurz prüfen, dann loslegen',exact=True)).to_be_visible()
    assert page.locator('.task-page .btn-primary:visible').count()==1
    page.get_by_role('button',name='Aufgabe anlegen',exact=True).click()
    expect(page).to_have_url(re.compile(r'/tasks\?view=list$'))
    expect(page.get_by_role('link',name='Schnell erfasst',exact=True)).to_be_visible()
    page.get_by_text('Schnell erfassen', exact=True).click()
    multiple = 'Muster prüfen @Mara @"Prüfung Team"'
    page.locator('#capture-text').fill(multiple)
    page.locator('#capture-text').press('Enter')
    expect(page.get_by_text('Im Text stehen mehrere Namensangaben.', exact=False)).to_be_visible()
    # Tom Select enhances the visible picker; the select still holds the submitted value.
    expect(page.get_by_role('combobox', name='Verantwortlich', exact=True)).to_be_visible()
    expect(page.locator('#capture-person')).to_have_value('')
    expect(page.locator('#capture-title-input')).to_have_value(multiple)
    no_horizontal_scroll(page)
    assert not errors, '\n'.join(errors)


with tempfile.TemporaryDirectory(prefix='takt-browser-') as root:
    env={**os.environ,'DATA_DIR':root+'/data','RECORDINGS_DIR':root+'/recordings','CADDY_CONF_DIR':root+'/caddy',
         'PORTAL_ROOMS_FILE':root+'/rooms.json','PORTAL_CHAT_DIR':root+'/chat'}
    with (OUTPUT/'server.log').open('w') as log:
        server=subprocess.Popen([sys.executable,'-m','uvicorn','task_ui_app:app','--app-dir','tests/browser',
                                 '--host','127.0.0.1','--port','8765','--lifespan','off'],env=env,stdout=log,stderr=subprocess.STDOUT)
        try:
            for attempt in range(60):
                try:
                    if httpx.get(BASE+'/login',timeout=1).status_code==200:break
                except httpx.HTTPError:pass
                if server.poll() is not None:raise RuntimeError('Test server failed to start; see server.log')
                time.sleep(.25)
            else:raise RuntimeError('Test server did not become ready')
            with sync_playwright() as playwright:
                executable = os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH')
                browser=playwright.chromium.launch(**({'executable_path': executable} if executable else {}))
                try:
                    page=browser.new_page(viewport={'width':1440,'height':1000},color_scheme='light',reduced_motion='reduce',accept_downloads=True)
                    try:exercise(page)
                    except Exception:
                        capture(page,'failure')
                        raise
                finally:browser.close()
        finally:
            server.terminate()
            try:server.wait(timeout=5)
            except subprocess.TimeoutExpired:server.kill();server.wait(timeout=5)
print('Browser task flows passed: form, files, checklist, quick capture, keyboard, themes and mobile layouts.')
