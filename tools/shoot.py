"""Render preview screenshots with headless Chrome (Playwright). Run with a Python that has playwright."""
import asyncio, os
from playwright.async_api import async_playwright
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
URL = 'file://' + os.path.join(HERE, 'dashboard.html')
OUT = os.path.join(HERE, 'preview'); os.makedirs(OUT, exist_ok=True)
TILES = """()=>{const t=[...document.querySelectorAll('.leaflet-tile')];return t.length>0 && t.every(x=>x.complete && x.classList.contains('leaflet-tile-loaded'))}"""
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path='/usr/bin/google-chrome', args=['--no-sandbox'])
        for name, (w, h), mobile in [('desktop', (1280, 860), False), ('mobile', (390, 844), True)]:
            ctx = await b.new_context(viewport={'width': w, 'height': h}, device_scale_factor=2 if mobile else 1, is_mobile=mobile, has_touch=mobile, locale='en-GB', timezone_id='Asia/Kuala_Lumpur')
            page = await ctx.new_page(); errs = []
            page.on('console', lambda m: errs.append(m.text) if m.type in ('error', 'warning') else None); page.on('pageerror', lambda e: errs.append(str(e)))
            await page.goto(URL); await page.wait_for_function('window.__hpReady === true'); await page.wait_for_timeout(600)
            print(name, await page.inner_text('#result-count'))
            if name == 'desktop':
                await page.screenshot(path=f'{OUT}/desktop-cards.png', full_page=False)
                await page.evaluate("document.getElementById('areas-title').scrollIntoView({block:'start'})"); await page.wait_for_timeout(300)
                await page.screenshot(path=f'{OUT}/desktop-cards-grid.png')
                await page.screenshot(path=f'{OUT}/desktop-full.png', full_page=True)
                await page.click('#view-map'); await page.wait_for_function(TILES, timeout=60000)
                await page.evaluate("document.getElementById('areas-title').scrollIntoView({block:'start'})"); await page.wait_for_timeout(500)
                await page.wait_for_function(TILES, timeout=60000); await page.wait_for_timeout(800)
                await page.screenshot(path=f'{OUT}/desktop-map.png')
                await page.evaluate("window.__hpOpen('nb-mont-kiara')"); await page.wait_for_timeout(700)
                await page.wait_for_function(TILES, timeout=60000); await page.wait_for_timeout(500)
                await page.screenshot(path=f'{OUT}/desktop-map-popup.png')
                await page.click('#view-cards')
                await page.evaluate("document.getElementById('trend-title').scrollIntoView({block:'start'})"); await page.wait_for_timeout(500)
                await page.screenshot(path=f'{OUT}/desktop-trends.png')
                await page.evaluate("document.getElementById('calc-title').scrollIntoView({block:'start'})"); await page.wait_for_timeout(400)
                await page.screenshot(path=f'{OUT}/desktop-calculator-insights.png')
                await page.evaluate("document.getElementById('src-title').scrollIntoView({block:'start'})"); await page.wait_for_timeout(300)
                await page.screenshot(path=f'{OUT}/desktop-sources.png')
            else:
                await page.screenshot(path=f'{OUT}/mobile-top.png')
                await page.screenshot(path=f'{OUT}/mobile-full.png', full_page=True)
                await page.click('#view-map'); await page.wait_for_function(TILES, timeout=60000)
                await page.evaluate("document.getElementById('map-panel').scrollIntoView({block:'center'})"); await page.wait_for_timeout(500)
                await page.wait_for_function(TILES, timeout=60000); await page.wait_for_timeout(800)
                await page.screenshot(path=f'{OUT}/mobile-map.png')
                await page.click('#view-cards')
            print(' errors:', errs)
            await ctx.close()
        await b.close()
asyncio.run(main())
