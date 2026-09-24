---
name: Multi-Agent Task Orchestrator
description: A focused run view for plan review, execution, and delivery approval
colors:
  primary: "#0e6a5b"
  primary-deep: "#0b5146"
  primary-soft: "#e7f3ed"
  page: "#f7f9f6"
  surface: "#ffffff"
  ink: "#172321"
  muted: "#53615c"
  line: "#dbe4dd"
  warning: "#99472c"
  warning-soft: "#fff5ee"
  danger: "#9b343a"
typography:
  headline:
    fontFamily: "ui-sans-serif, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: "32px"
    fontWeight: 700
    lineHeight: 1.16
    letterSpacing: "-0.035em"
  body:
    fontFamily: "ui-sans-serif, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: "15px"
    lineHeight: 1.5
  label:
    fontFamily: "ui-sans-serif, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: "12px"
    fontWeight: 700
rounded:
  control: "8px"
  panel: "14px"
spacing:
  tight: "10px"
  panel-gap: "28px"
  panel-inset: "34px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.surface}"
    rounded: "{rounded.control}"
    height: "42px"
  button-primary-hover:
    backgroundColor: "{colors.primary-deep}"
    textColor: "{colors.surface}"
    rounded: "{rounded.control}"
---

# Design system: Multi-Agent Task Orchestrator

## Overview

**Creative North Star: "One run, one next step"**

The screen shows one run at a time and makes its next decision obvious. The operator can expand the plan, report, and audit history when needed. Approval always shows the recipient and full message.

**Key Characteristics:**

- A light work surface and dark global header.
- Teal marks the primary action and successful state; coral marks approval.
- A short three-stage progress line summarizes planning, work, and send.

## Colors

The palette uses one primary accent for actions and progress. Warning and error colors communicate the states that require attention. The frontmatter values are the source of truth.

**The State Color Rule.** Reserve teal for actions, selected items, and completed steps. Use coral for an approval waiting on a person.

## Typography

The app uses one system sans family for headings, controls, and body text. The main page title is 32px on desktop; run titles are 24px; section headings are 15–18px. Report text uses a monospace face because it represents the generated text artifact.

**The Operator Scale Rule.** Give decisions and run status more weight than metadata. Use compact labels for IDs, timestamps, and tool names.

## Layout

The desktop work area is a centered, single-column view. The creation form appears on its own; a selected run replaces it. A run picker and New run button sit beside the page heading. Plan, report, and activity use disclosure rows below the active decision. At 700px, the heading actions and run details stack vertically.

## Elevation & Depth

The page is flat by default. Thin borders separate white panels from the pale page. Only the transient toast and empty-state symbol use soft offset shadows.

## Shapes

Fields and buttons use gently curved 9px corners. Major panels use 16px corners. Small state badges are rounded capsules. Status dots stay small and carry a text label nearby.

## Components

### Buttons

Primary actions use teal with white text and a darker teal hover state. Secondary actions are white with a border. Rejection uses a red text and border treatment. Buttons have visible keyboard focus and pressed feedback.

### Inputs

Labels sit above fields. Inputs use a pale fill and a neutral border, then switch to teal border and focus ring while active. Form errors appear inline near the submit action.

### Run progress

Three numbered stages, Plan, Work, and Send, show where a run is now. Completed stages use a teal rule; the current stage uses dark teal. Stage text remains present so color is never the only status cue.

### Approval panel

The approval panel uses a coral-tinted surface. It shows the exact recipient, subject, and scrollable full message before the send control. The report hash is available under Technical details. The rejection action stays visually separate.

## Do's and Don'ts

### Do:

- **Do** name the action on each button, especially "Confirm and start" and "Approve and send".
- **Do** keep state and the next decision visible; use disclosure rows for finished steps, report, and history.
- **Do** label fictional source data and demo delivery in the UI.

### Don't:

- **Don't** replace action details with a vague approval prompt.
- **Don't** use color without adjacent status text.
- **Don't** add extra boxes around every step or event; the current list structure uses dividers.
