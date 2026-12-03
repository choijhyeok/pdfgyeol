//! Fold insurance structure over evidence prepared in resolved page order.

use pyo3::prelude::*;

type Article = (u16, u16);
type Column = Vec<usize>;
// Column, left edge, policy left edge, policy article, dedicated, last cited article.
type Quote = (Column, f64, f64, Option<Article>, bool, Option<Article>);
// Root, column, left edge, font size, article, law marker, policy boundary, policy wording.
type Line = (bool, Column, f64, f64, Option<Article>, u8, bool, bool);
type StatuteResult = (Vec<usize>, Vec<usize>, Option<Quote>);

const LAW_NAME: u8 = 1;
const LAW_LABEL: u8 = 2;
const LAW_DIVIDER: u8 = 3;

fn next_article(article: Article, (number, sub): Article) -> bool {
    (number.checked_add(1) == Some(article.0) && article.1 == 0)
        || (article.0 == number && sub.checked_add(1) == Some(article.1))
}

fn contains(quote: &Quote, line: &Line) -> bool {
    let (column, left, policy_left, policy_article, _, last_cited) = quote;
    let (_, line_column, x, size, article, _, boundary, policy_wording) = line;
    let tolerance = size * 0.45;
    if line_column != column || *x < left - tolerance || *boundary {
        return false;
    }
    if let (Some(article), Some(policy), Some(cited)) = (article, policy_article, last_cited) {
        if (x - policy_left).abs() <= 3.0_f64.max(tolerance) && next_article(*article, *policy) {
            return next_article(*article, *cited) && !policy_wording;
        }
    }
    true
}

fn starts(lines: &[Line]) -> bool {
    let (_, column, x, size, _, marker, _, _) = &lines[0];
    let left = x - size * 0.45;
    for (offset, (root, other_column, x, _, article, next_marker, _, _)) in
        lines.iter().skip(1).take(2).enumerate()
    {
        if !root || column != other_column || *x < left {
            break;
        }
        if article.is_some() {
            return true;
        }
        if *marker != LAW_DIVIDER || offset != 0 || !matches!(*next_marker, LAW_NAME | LAW_LABEL) {
            break;
        }
    }
    false
}

#[pyfunction]
#[pyo3(signature = (lines, carry))]
pub(crate) fn insurance_statutes(lines: Vec<Line>, carry: Option<Quote>) -> StatuteResult {
    let mut quote = carry.filter(|quote| {
        lines.first().is_some_and(|line| {
            let (root, _, _, size, article, marker, _, _) = line;
            *root
                && (article.is_some()
                    || *marker == LAW_LABEL
                    || quote.1 - quote.2 >= size * 0.7
                    || quote.4)
                && contains(quote, line)
        })
    });
    let mut previous_left = None;
    let mut policy_article = None;
    let mut policy_left = 0.0;
    let mut removed = Vec::new();
    let mut uncertain = Vec::new();
    for (index, line) in lines.iter().enumerate() {
        let (root, column, x, _, article, marker, _, _) = line;
        if let Some(active) = quote.as_mut() {
            if contains(active, line) {
                if article.is_some() {
                    active.5 = *article;
                }
                removed.push(index);
                continue;
            }
            quote = None;
        }
        let dedicated = *marker == LAW_DIVIDER;
        if (dedicated || *marker == LAW_LABEL) && starts(&lines[index..]) {
            let left = if policy_article.is_some() {
                policy_left
            } else {
                previous_left.unwrap_or(*x)
            };
            quote = Some((column.clone(), *x, left, policy_article, dedicated, None));
            removed.push(index);
            continue;
        }
        if dedicated {
            uncertain.push(index);
        }
        if *root {
            previous_left = Some(*x);
            if article.is_some() {
                policy_article = *article;
                policy_left = *x;
            }
        }
    }
    (removed, uncertain, quote)
}

const OUTLINE_RESET: i8 = -1;
const OUTLINE_RIDER: i8 = -2;
const OUTLINE_RESTORE: i8 = -3;
const OUTLINE_BASE_POLICY: i8 = -4;

#[pyfunction]
pub(crate) fn insurance_outline(events: Vec<i8>) -> Vec<Vec<usize>> {
    let mut stack = Vec::new();
    let mut saved = None;
    let mut heading = 0;
    let mut paths = vec![Vec::new()];
    for event in events {
        match event {
            OUTLINE_RESET => {
                stack.clear();
                saved = None;
            }
            OUTLINE_RIDER => {
                if let Some(previous) = &saved {
                    stack.clone_from(previous);
                }
                saved = Some(stack.clone());
            }
            OUTLINE_RESTORE | OUTLINE_BASE_POLICY => {
                if let Some(previous) = saved.take() {
                    stack = previous;
                }
                if event == OUTLINE_BASE_POLICY {
                    stack.retain(|&(rank, _)| rank == 0);
                }
            }
            rank => {
                if rank == 0 {
                    saved = None;
                }
                while stack.last().is_some_and(|&(previous, _)| previous >= rank) {
                    stack.pop();
                }
                stack.push((rank, heading));
                heading += 1;
            }
        }
        paths.push(stack.iter().map(|&(_, heading)| heading).collect());
    }
    paths
}
