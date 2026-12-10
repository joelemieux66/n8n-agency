import { defineConfig } from 'astro/config';
import sitemap from '@astrojs/sitemap';

// n8n Agency marketing site — static, deployed to Cloudflare Pages (ageniusdesk.com)
export default defineConfig({
  site: 'https://ageniusdesk.com',
  integrations: [sitemap()],
  build: { inlineStylesheets: 'auto' },
});
