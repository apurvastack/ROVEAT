---
name: "ROVEAT — Bangalore Intelligent Dining"
description: "Warm, editorial, and intelligent restaurant discovery design system pairing Midnight Espresso, Jasmine Ivory, Ember Terracotta, Royal Saffron, and Deep Plum."
---

## Overview

ROVEAT is an intelligent restaurant discovery platform for Bangalore, India — *"Eat where Bangalore is going. Smarter ways to find great food."* The design system blends Airbnb's spatial clarity, Michelin Guide's editorial restraint, and a warm South Indian soul.

- **Audience:** Curious Bangalore diners, foodies, and weekend explorers seeking trusted, mood-aware recommendations across Indiranagar, Koramangala, Jayanagar, Malleshwaram, HSR Layout, Whitefield, and Church Street.
- **Design Style:** Warm Editorial Minimalism with subtle glassmorphism on floating overlays, soft layered ambient shadows, generous 24px rounded surfaces, and thin Royal Saffron hairline accents.
- **Theme Polarity:** Light-first on **Jasmine Ivory** (`#FBF6EE`) with **Champagne** (`#F1E4CF`) elevated cards and chips, anchored by dramatic dark **Midnight Espresso** (`#1A1210`) and **Deep Plum** (`#3B1F2B`) hero, AI Smart Pick, and footer bands.

## Colors

The palette preserves ROVEAT's eight signature brand colors verbatim alongside contrast-safe companion tones from the tonal spread for accessible text, subtle borders, and elevated containers.

- **Midnight Espresso (`#1A1210`):** Primary headings on light surfaces, dark hero/footer grounds, and high-contrast ink.
- **Ember Terracotta (`#D9542B`):** Primary interactive accent, active mood chips, map pins, and primary CTAs.
- **Royal Saffron (`#E8A33D`):** Star ratings, premium badges, AI match highlights, and 1px hairline accents.
- **Deep Plum (`#3B1F2B`):** Signature hero gradient anchor and AI "Smart Pick" section ground.
- **Jasmine Ivory (`#FBF6EE`):** Primary light page canvas.
- **Champagne (`#F1E4CF`):** Tonal card surfaces, category chips, and search/input wells.
- **Curry Leaf (`#5E7A4E`):** "Open now" live status and pure-veg indicators.
- **Smoke (`#8A817C`):** Secondary metadata, distances, and supporting captions.

```yaml
colors:
  midnight-espresso: "#1A1210"
  ember-terracotta: "#D9542B"
  ember-terracotta-deep: "#AC340B"
  ember-terracotta-soft: "#FFEDE8"
  royal-saffron: "#E8A33D"
  royal-saffron-soft: "#FFEEDD"
  deep-plum: "#3B1F2B"
  deep-plum-surface: "#2D131F"
  deep-plum-elevated: "#452834"
  jasmine-ivory: "#FBF6EE"
  champagne: "#F1E4CF"
  champagne-soft: "#FCEFDA"
  champagne-border: "#D1C5B1"
  curry-leaf: "#5E7A4E"
  curry-leaf-soft: "#DAFBC4"
  smoke: "#8A817C"
  smoke-dark: "#4C4541"
  pure-white: "#FFFFFF"
  light:
    primary: "#AC340B"
    on-primary: "#FFFFFF"
    secondary: "#5E7A4E"
    on-secondary: "#FFFFFF"
    surface: "#FBF6EE"
    surface-container: "#F1E4CF"
    surface-container-high: "#FFFFFF"
    on-surface: "#1A1210"
    on-surface-muted: "#4C4541"
    outline: "#D1C5B1"
  dark:
    primary: "#D9542B"
    on-primary: "#1A1210"
    surface: "#1A1210"
    surface-container: "#3B1F2B"
    surface-container-high: "#452834"
    on-surface: "#FBF6EE"
    on-surface-muted: "#D1C5B1"
    outline: "#5E3D4A"
```

## Typography

**Sora** delivers geometric confidence for display headlines, section titles, and restaurant names. **Inter** handles body copy, metadata, distances, and UI labels with crisp legibility across desktop and mobile. Tabular numerals (`tabular-nums`) are mandatory on ratings, prices (`₹`), distances, and restaurant counts.

```yaml
typography:
  display-xl:
    fontFamily: "Sora"
    fontSize: 56px
    fontWeight: 700
    lineHeight: 64px
    letterSpacing: -1.2px
  display-xl-mobile:
    fontFamily: "Sora"
    fontSize: 32px
    fontWeight: 700
    lineHeight: 38px
    letterSpacing: -0.6px
  headline-lg:
    fontFamily: "Sora"
    fontSize: 36px
    fontWeight: 700
    lineHeight: 44px
    letterSpacing: -0.7px
  headline-lg-mobile:
    fontFamily: "Sora"
    fontSize: 26px
    fontWeight: 700
    lineHeight: 32px
    letterSpacing: -0.4px
  headline-md:
    fontFamily: "Sora"
    fontSize: 24px
    fontWeight: 600
    lineHeight: 32px
    letterSpacing: -0.3px
  title-lg:
    fontFamily: "Sora"
    fontSize: 18px
    fontWeight: 600
    lineHeight: 24px
    letterSpacing: -0.2px
  title-md:
    fontFamily: "Sora"
    fontSize: 16px
    fontWeight: 600
    lineHeight: 22px
    letterSpacing: -0.1px
  body-lg:
    fontFamily: "Inter"
    fontSize: 17px
    fontWeight: 400
    lineHeight: 26px
    letterSpacing: 0px
  body-md:
    fontFamily: "Inter"
    fontSize: 15px
    fontWeight: 400
    lineHeight: 22px
    letterSpacing: 0px
  body-sm:
    fontFamily: "Inter"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 18px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Inter"
    fontSize: 15px
    fontWeight: 600
    lineHeight: 20px
    letterSpacing: 0.1px
  label-md:
    fontFamily: "Inter"
    fontSize: 13px
    fontWeight: 600
    lineHeight: 18px
    letterSpacing: 0.1px
  label-sm:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 600
    lineHeight: 14px
    letterSpacing: 0.4px
```

## Layout & Spacing

Desktop uses a centered 12-column grid (max-width `1280px`) with generous `32px` page margins and `24px`–`32px` column gutters, breathing generously (`72px`–`96px` vertical section rhythm). Mobile (`390px`) collapses multi-column grids to single-column stacks or horizontal snap carousels with `16px`–`20px` side margins and a floating pill bottom navigation bar with `96px` bottom clearance.

```yaml
spacing:
  gutter-xs: 4px
  gutter-sm: 8px
  gutter-md: 16px
  gutter-lg: 24px
  gutter-xl: 32px
  section-sm: 48px
  section-lg: 80px
  page-margin: 32px
  page-margin-mobile: 20px
```

## Elevation & Depth

ROVEAT pairs tonal layering (**Jasmine Ivory** → **Champagne** → **Pure White**) with soft, warm-tinted ambient shadows (`rgba(26, 18, 16, 0.08)` resting, `rgba(26, 18, 16, 0.16)` on hover) and subtle glassmorphism (`backdrop-blur-md` with translucent dark/light fills) on the sticky navbar, hero search bar, floating heart buttons, and mobile pill dock. Thin `1px` Royal Saffron hairline borders (`border-royal-saffron/30`) accent premium AI Smart Pick cards and editorial callouts without visual clutter.

## Shapes

Generous, friendly curvature defines ROVEAT's tactile warmth: `24px` (`rounded-xl`) on restaurant cards, neighbourhood tiles, and editorial feature cards; `9999px` (`rounded-full`) on category/mood chips, search bars, primary CTAs, circular heart buttons, and the floating mobile bottom nav; and `16px` (`rounded-lg`) on list thumbnails.

```yaml
rounded:
  sm: 8px
  DEFAULT: 12px
  md: 16px
  lg: 20px
  xl: 24px
  full: 9999px
```

## Motion & Micro-interaction

Motion feels effortless, calm, and tactile. Hovering a restaurant card lifts it `6px` with a deeper shadow while its photography zooms `1.05x`. Mood chips fill with Ember Terracotta in `200ms` ease. Heart buttons pop with a springy scale burst when tapped. Hero food imagery floats gently, and map pins drop in with a subtle bounce. All animations respect `prefers-reduced-motion` and animate only `transform`, `opacity`, and `color`.

```yaml
motion:
  chip-fill:
    duration: 200ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
  card-lift:
    duration: 300ms
    delay: 0ms
    timingFunction: cubic-bezier(0.22, 1, 0.36, 1)
  heart-pop:
    duration: 350ms
    delay: 0ms
    timingFunction: cubic-bezier(0.34, 1.56, 0.64, 1)
  surface-enter:
    duration: 450ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
```

## Voice & Content Strategy

ROVEAT speaks like a knowledgeable Bangalore local with refined taste: warm, direct, and unpretentious.

- **Capitalisation:** Sentence case for headlines, sub-lines, chips, and buttons (*"Eat where Bangalore is going"*, *"Get Directions"*, *"94% match"*).
- **Locality & Currency:** Authentic Bangalore neighbourhoods (Indiranagar, Koramangala, Jayanagar, Malleshwaram, HSR Layout, Whitefield, Church Street) and Indian Rupee (`₹`) pricing or `₹₹` price tiers.
- **Action Labels:** Clear verb-first CTAs (*"Get Directions"*, *"Explore Indiranagar"*, *"Get the app"*).

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Chip** → `@components/chip.html` — `chip-action`, `chip-input`, `chip-with-icon`
- **Searchbar** → `@components/searchbar.html` — `searchbar-standard`, `searchbar-with-suggestions`
- **Typography** → `@components/typography.html` — `typography-display`, `typography-body`, `typography-label`
