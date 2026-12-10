// Employment Blaster: sheet sync endpoint, Gmail drafts, sent tracking, Graph tab.
//
// Paste this into the Google Sheet: Extensions > Apps Script, replace the
// contents of Code.gs with this, save. Pick the function `setup` in the
// toolbar dropdown and press Run once: Google asks you to authorise Gmail
// and Drive, accept. Then Deploy > Manage deployments > edit the existing
// deployment > Version: New version > Deploy (the web app URL stays the same).
//
// What it does:
//   doPost          the app rewrites Outreach, Jobs and Companies after every
//                   step. Columns you fill by hand (Status, Sent On, LinkedIn,
//                   Reply, Notes; on Jobs: Application, Interview, Rejected,
//                   Applied On, Notes) survive, matched by company plus name,
//                   or company plus job link. Outreach rows already DRAFTED,
//                   SENT or BOUNCED are kept exactly as they are, and rows you
//                   added by hand are never dropped. Then every tab is sorted
//                   by stage (interview, applied, the rest, rejected last).
//                   CV PDFs travel in the payload, are stored in the Drive
//                   folder "Employment Blaster CVs", and the CV column links to them.
//   Menu Employment Blaster > Create Gmail drafts: every Outreach row with an address,
//                   a text and Status READY becomes a Gmail draft with the CV
//                   attached; Status turns DRAFTED. Nothing is ever sent.
//   Every 30 min    checkSent looks in Gmail's Sent folder for each DRAFTED row
//                   (same address, same subject) and sets Status SENT plus the
//                   date in Sent On. Installed by `setup`.
//   Graph tab       per company: contacts, drafted, sent, replies, LinkedIn
//                   requests / connections / messages, applications, with a
//                   chart. Rebuilt on every sync and every sent check.
//
// Status values in Outreach: READY (app), DRAFTED (menu), SENT (automatic),
// SKIP / BOUNCED (you). LinkedIn column: Requested / Connected / Messaged /
// Replied (you). Jobs: Application / Interview / Rejected, each Yes or No
// (you). Changing any of them re-sorts Outreach, Jobs and Companies.

var CV_FOLDER = 'Employment Blaster CVs';
var LABEL_ROOT = 'Jobs';          // Gmail label; one sub-label per company under it

var LABEL_CACHE_ = {};
function labelFor_(company) {
  var name = LABEL_ROOT + '/' + String(company || 'Other').replace(/[\/]/g, '-').trim();
  if (LABEL_CACHE_[name]) return LABEL_CACHE_[name];
  if (!LABEL_CACHE_[LABEL_ROOT]) {
    LABEL_CACHE_[LABEL_ROOT] = GmailApp.getUserLabelByName(LABEL_ROOT) || GmailApp.createLabel(LABEL_ROOT);
  }
  LABEL_CACHE_[name] = GmailApp.getUserLabelByName(name) || GmailApp.createLabel(name);
  return LABEL_CACHE_[name];
}

// Gmail has a daily limit on how often a script may read it. Everything
// below reads Gmail ONCE per run and looks addresses up in memory, instead
// of one search per row (hundreds of rows used to exhaust the limit).
function sentIndex_(days) {
  var idx = {};
  for (var start = 0; start < 500; start += 100) {
    var threads = GmailApp.search('in:sent newer_than:' + days + 'd', start, 100);
    if (!threads.length) break;
    threads.forEach(function (t) {
      t.getMessages().forEach(function (m) {
        if (m.isDraft()) return;
        String(m.getTo() + ',' + m.getCc()).toLowerCase().split(/[,;]/).forEach(function (a) {
          var mm = a.match(/[\w.+'-]+@[\w.-]+/);
          if (!mm) return;
          var key = mm[0];
          if (!idx[key] || idx[key].date < m.getDate()) idx[key] = { date: m.getDate(), thread: t };
        });
      });
    });
    if (threads.length < 100) break;
  }
  return idx;
}

function draftIndex_() {
  var idx = {};
  GmailApp.getDrafts().forEach(function (d) {
    var m = d.getMessage();
    String(m.getTo()).toLowerCase().split(/[,;]/).forEach(function (a) {
      var mm = a.match(/[\w.+'-]+@[\w.-]+/);
      if (mm) idx[mm[0]] = m.getThread();
    });
  });
  return idx;
}

// Signature appended to every draft, under the "Best regards, Your Name" the text already ends with: picture, then title, phone and links.
// The picture comes from config/signature.jpg via the sync (stored in the
// Drive folder as signature.jpg) and is embedded inline, not linked.
// The details come from the app (Setup > Signature) with every sync and are
// kept in the script properties. Nothing to edit here.
function sig_() {
  var raw = PropertiesService.getScriptProperties().getProperty('signature');
  var s = raw ? JSON.parse(raw) : {};
  ['name', 'title', 'city', 'phone', 'linkedin', 'github', 'portfolio', 'email'].forEach(function (k) { s[k] = s[k] || ''; });
  return s;
}

function sigUrl_(u) { return /^https?:\/\//.test(u) ? u : 'https://' + u; }

function sigLinks_(s) {
  var out = [];
  if (s.linkedin) out.push(['LinkedIn', sigUrl_(s.linkedin)]);
  if (s.github) out.push(['GitHub', sigUrl_(s.github)]);
  if (s.portfolio) out.push(['Portfolio', sigUrl_(s.portfolio)]);
  return out;
}

function signatureText_() {
  var s = sig_();
  var l2 = [s.title, s.city].filter(String).join(' · ');
  var l3 = [s.phone].filter(String).concat(sigLinks_(s).map(function (x) { return x[1]; })).join(' · ');
  return ['Best regards,', s.name, l2, l3].filter(String).join('\n');
}

function signatureHtml_(hasPic) {
  var s = sig_();
  var grey = 'color:#5f6368;font-size:12px;line-height:1.5;';
  var pic = hasPic
    ? '<div style="margin:12px 0 8px"><img src="cid:sig" width="72" height="72" alt="" ' +
      'style="width:72px;height:72px;border-radius:50%;display:block"></div>'
    : '<div style="height:8px"></div>';
  var l2 = [s.title, s.city].filter(String).join(' · ');
  var parts = [s.phone].filter(String).concat(sigLinks_(s).map(function (x) {
    return '<a href="' + x[1] + '" style="color:#1a73e8;text-decoration:none">' + x[0] + '</a>';
  }));
  return '<div style="margin-top:16px">Best regards,<br>' + s.name + '</div>' + pic +
    (l2 ? '<div style="' + grey + '">' + l2 + '</div>' : '') +
    (parts.length ? '<div style="' + grey + '">' + parts.join(' · ') + '</div>' : '');
}

function signaturePic_() {
  var it = cvFolder_().getFilesByName('signature.jpg');
  return it.hasNext() ? it.next().getBlob().setName('signature.jpg') : null;
}

// Alerts block when a function is run from the script editor; log instead.
function say_(msg) {
  try { SpreadsheetApp.getUi().alert(msg); } catch (e) { Logger.log(msg); }
}

function onOpen() {
  SpreadsheetApp.getUi().createMenu('Employment Blaster')
    .addItem('Create Gmail drafts', 'createDrafts')
    .addItem('Create drafts for selected rows', 'createDraftsForSelection')
    .addSeparator()
    .addItem('Check what was sent', 'checkSent')
    .addItem('Rebuild Graph tab', 'buildGraph')
    .addItem('Sort by stage (interview, applied, rest, rejected)', 'sortAll_')
    .addItem('Archive Gmail threads of rejected companies', 'archiveRejected')
    .addItem('Remove jobs marked Delete now', 'purgeDeleted')
    .addToUi();
}

// Run once from the editor: authorises Gmail and Drive, installs the
// half-hourly sent check, builds the Graph tab.
function setup() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'checkSent') ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger('checkSent').timeBased().everyMinutes(30).create();
  cvFolder_();
  GmailApp.getDrafts();
  buildGraph();
  Logger.log('Setup done: sent check every 30 minutes, Graph tab built.');
}

// ------------------------------------------------------------- sync endpoint

function doPost(e) {
  // Two syncs at once would interleave their writes and sorts and leave the
  // tabs scrambled: each waits for the previous one to finish.
  var lock = LockService.getScriptLock();
  lock.waitLock(300000);
  try { return doPost_(e); } finally { lock.releaseLock(); }
}

function doPost_(e) {
  var data = JSON.parse(e.postData.contents);
  if (data.action === 'drafts') {
    // the app's "Create Gmail drafts" button: same as the sheet menu
    var res = createDrafts_(null);
    return ContentService.createTextOutput(JSON.stringify({ drafts: res }))
      .setMimeType(ContentService.MimeType.JSON);
  }
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var out = {};
  var cvLinks = storeCvs_(data.cvs || {});
  out.cvs = Object.keys(cvLinks).length;
  if (data.signature) {
    PropertiesService.getScriptProperties().setProperty('signature', JSON.stringify(data.signature));
  }
  if (data.signature_image) {
    var folder = cvFolder_();
    var ex = folder.getFilesByName('signature.jpg');
    if (!ex.hasNext()) {
      folder.createFile(Utilities.newBlob(Utilities.base64Decode(data.signature_image), 'image/jpeg', 'signature.jpg'));
      out.signature = 'stored';
    }
  }

  ['outreach', 'jobs', 'companies'].forEach(function (name) {
    var block = data[name];
    if (!block) return;
    var title = name.charAt(0).toUpperCase() + name.slice(1);
    var sh = ss.getSheetByName(title) || ss.insertSheet(title);
    var cvCol = block.headers.indexOf('CV');
    var keep = block.keep_cols || (block.status_col >= 0 ? [block.status_col] : []);

    // Remember what was filled by hand, keyed by the row's identity.
    var kept = {};
    var full = {}, order = [];      // every old row by header, to keep sheet-only rows
    if (keep.length && sh.getLastRow() > 1) {
      var oldHeaders = sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0];
      var old = sh.getRange(2, 1, sh.getLastRow() - 1, sh.getLastColumn()).getValues();
      old.forEach(function (row) {
        var key = block.key_cols.map(function (i) { return String(row[i] || '').trim().toLowerCase(); }).join('|');
        if (!key.replace(/\|/g, '')) return;
        var vals = {};
        keep.forEach(function (ci) {
          // match by header name so a column added later still lines up
          var oi = oldHeaders.indexOf(block.headers[ci]);
          if (oi >= 0 && row[oi] !== '' && row[oi] !== null) vals[ci] = row[oi];
        });
        // One-time move from the old single Jobs "Status" to the three Yes/No columns.
        if (name === 'jobs' && oldHeaders.indexOf('Application') < 0 && oldHeaders.indexOf('Status') >= 0) {
          var st = String(row[oldHeaders.indexOf('Status')] || '').trim().toLowerCase();
          var ai = block.headers.indexOf('Application'), ii = block.headers.indexOf('Interview'),
              ri = block.headers.indexOf('Rejected');
          if (['applied', 'interview', 'offer', 'rejected'].indexOf(st) >= 0) vals[ai] = 'Yes';
          if (st === 'interview' || st === 'offer') vals[ii] = 'Yes';
          if (st === 'rejected') vals[ri] = 'Yes';
          var ni = block.headers.indexOf('Notes');
          if (st === 'closed application' && !vals[ni]) vals[ni] = 'Posting closed before applying';
        }
        kept[key] = vals;
        var byHead = {};
        oldHeaders.forEach(function (hd, oi) { if (hd) byHead[hd] = row[oi]; });
        if (!full[key]) order.push(key);
        full[key] = byHead;
      });
    }

    // Rows moved to the Deleted tab never come back from the app.
    var gone = deletedKeys_(ss);
    block.rows = block.rows.filter(function (row) {
      var co = String(row[0] || '').trim().toLowerCase();
      if (name === 'jobs') {
        var k = block.key_cols.map(function (i) { return String(row[i] || '').trim().toLowerCase(); }).join('|');
        return !gone.jobs[k] && !gone.companies[co];
      }
      return !gone.companies[co];
    });

    var seen = {};
    var stCol = block.status_col >= 0 ? block.headers[block.status_col] : null;
    var fromOld = function (byHead) {
      return block.headers.map(function (hd) { return byHead[hd] === undefined ? '' : byHead[hd]; });
    };
    var rows = block.rows.map(function (row) {
      var key = block.key_cols.map(function (i) { return String(row[i] || '').trim().toLowerCase(); }).join('|');
      seen[key] = true;
      var old = full[key];
      // A contact already drafted or sent was finished by hand: keep the whole row as it is.
      if (name === 'outreach' && old && ['DRAFTED', 'SENT', 'BOUNCED'].indexOf(String(old[stCol] || '').toUpperCase()) >= 0) {
        return fromOld(old);
      }
      var vals = kept[key] || {};
      Object.keys(vals).forEach(function (ci) { row[ci] = vals[ci]; });
      if (cvCol >= 0 && cvLinks[row[0]]) row[cvCol] = cvLinks[row[0]];
      return row;
    });
    // Rows that exist only in the sheet (added by hand) stay, at the end.
    order.forEach(function (key) { if (!seen[key]) rows.push(fromOld(full[key])); });

    sh.clearContents();
    // Old dropdown rules (from an earlier column layout or list) would reject
    // the new values and abort the whole sync: drop them all before writing.
    sh.getRange(1, 1, sh.getMaxRows(), sh.getMaxColumns()).clearDataValidations();
    sh.getRange(1, 1, 1, block.headers.length).setValues([block.headers])
      .setFontWeight('bold').setBackground('#1f3864').setFontColor('#ffffff');
    if (rows.length) sh.getRange(2, 1, rows.length, block.headers.length).setValues(rows);
    sh.setFrozenRows(1);
    applyDropdowns_(sh, block.dropdowns || {}, Math.max(rows.length, 1000));
    out[name] = rows.length;
  });
  try { sortAll_(); } catch (err) { out.sort_error = String(err); }
  try { buildGraph(); } catch (err) { out.graph_error = String(err); }
  return ContentService.createTextOutput(JSON.stringify(out))
    .setMimeType(ContentService.MimeType.JSON);
}

function doGet() {
  return ContentService.createTextOutput('Employment Blaster sync endpoint is up.');
}

function applyDropdowns_(sh, dropdowns, nRows) {
  Object.keys(dropdowns).forEach(function (ci) {
    var col = Number(ci) + 1;
    var rule = SpreadsheetApp.newDataValidation().requireValueInList(dropdowns[ci], true)
      .setAllowInvalid(true).build();
    sh.getRange(2, col, nRows, 1).setDataValidation(rule);
  });
}

// Save each company's CV as "<Company>.pdf" in the Drive folder, replacing
// the previous version. Returns {company: driveUrl}.
function storeCvs_(cvs) {
  var links = {};
  var names = Object.keys(cvs);
  if (!names.length) return links;
  var folder = cvFolder_();
  names.forEach(function (company) {
    var fname = company + '.pdf';
    var bytes = Utilities.base64Decode(cvs[company]);
    var existing = folder.getFilesByName(fname);
    var keep = null;
    while (existing.hasNext()) {
      var f = existing.next();
      // same CV already in Drive (same size): reuse it, no upload. This keeps
      // every sync well under Google's 6 minute limit.
      if (!keep && f.getSize() === bytes.length) { keep = f; continue; }
      f.setTrashed(true);
    }
    if (!keep) keep = folder.createFile(Utilities.newBlob(bytes, 'application/pdf', fname));
    links[company] = keep.getUrl();
  });
  return links;
}

function cvFolder_() {
  var it = DriveApp.getFoldersByName(CV_FOLDER);
  return it.hasNext() ? it.next() : DriveApp.createFolder(CV_FOLDER);
}

function cvFor_(company) {
  var it = cvFolder_().getFilesByName(company + '.pdf');
  return it.hasNext() ? it.next() : null;
}

function outreach_() {
  var sh = SpreadsheetApp.getActiveSpreadsheet().getSheetByName('Outreach');
  if (!sh || sh.getLastRow() < 2) return null;
  var headers = sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0];
  var col = {};
  headers.forEach(function (h, i) { col[h] = i; });
  var values = sh.getRange(2, 1, sh.getLastRow() - 1, sh.getLastColumn()).getValues();
  return { sh: sh, col: col, values: values };
}

// ----------------------------------------------------------- draft creation

function createDrafts() { createDrafts_(null); }

function createDraftsForSelection() {
  var range = SpreadsheetApp.getActiveRange();
  if (!range || range.getSheet().getName() !== 'Outreach') {
    say_('Select rows on the Outreach tab first.');
    return;
  }
  var picked = {};
  for (var r = range.getRow(); r < range.getRow() + range.getNumRows(); r++) picked[r] = true;
  createDrafts_(picked);
}

function createDrafts_(onlyRows) {
  var o = outreach_();
  if (!o) { say_('Outreach is empty.'); return; }
  var col = o.col, sh = o.sh;
  var need = ['Company', 'Name', 'Email', 'Email Status', 'Email Subject', 'Email Text', 'Status'];
  for (var i = 0; i < need.length; i++) {
    if (col[need[i]] === undefined) { say_('Column missing on Outreach: ' + need[i]); return; }
  }

  var made = 0, skipped = [], cvCache = {};
  var sentIdx = sentIndex_(180), draftIdx = draftIndex_();
  var pic = signaturePic_();
  var sigText = '\n\n' + signatureText_();
  var sigHtml = signatureHtml_(!!pic);
  // A company counts as reached once anyone there got an email (sent, drafted
  // or bounced) or a LinkedIn message, whatever the role. The bulk run leaves
  // reached companies alone; selected rows are drafted as asked.
  var reached = {};
  var liCol = col['LinkedIn'];
  o.values.forEach(function (row) {
    var co = String(row[col['Company']] || '').trim().toLowerCase();
    var st = String(row[col['Status']] || '').trim().toUpperCase();
    var li = liCol !== undefined ? String(row[liCol] || '').trim().toLowerCase() : '';
    if (co && (['SENT', 'DRAFTED', 'BOUNCED'].indexOf(st) >= 0 || li === 'messaged')) reached[co] = true;
  });
  var reachedSkipped = {};
  o.values.forEach(function (row, idx) {
    var rowNum = idx + 2;
    if (onlyRows && !onlyRows[rowNum]) return;
    if (!onlyRows && reached[String(row[col['Company']] || '').trim().toLowerCase()]) {
      reachedSkipped[String(row[col['Company']] || '').trim()] = true;
      return;
    }
    var status = String(row[col['Status']] || '').trim().toUpperCase();
    var email = String(row[col['Email']] || '').trim();
    var subject = String(row[col['Email Subject']] || '').trim();
    // the signature carries "Best regards, <name>": never twice
    var body = String(row[col['Email Text']] || '').trim()
      .replace(/\n*\s*Best regards,?\s*\n[^\n]*\s*$/i, '').trim();
    var company = String(row[col['Company']] || '').trim();
    var who = row[col['Name']] + ' (' + company + ')';

    if (!onlyRows && status !== 'READY' && status !== 'APPROVED' && status !== '') return;
    // the menu drafts the personalised Top 6 only; the rest on request
    // (select the rows, then "Create drafts for selected rows")
    if (!onlyRows && col['Priority'] !== undefined && String(row[col['Priority']] || '') !== 'Top 6') return;
    if (status === 'DRAFTED' || status === 'SENT' || status === 'SKIP' || status === 'BOUNCED') {
      if (onlyRows) skipped.push(who + ': already ' + status);
      return;
    }
    if (!email) { skipped.push(who + ': no address'); return; }
    if (String(row[col['Email Status']] || '').toLowerCase() === 'invalid') { skipped.push(who + ': address rejected by the mail server'); return; }
    if (!subject || !body) { skipped.push(who + ': no text yet'); return; }

    // Never a second email to the same person: if Gmail already holds a
    // sent message or a draft to this address, mark the row and move on.
    var key = email.toLowerCase();
    if (sentIdx[key]) {
      try { sentIdx[key].thread.addLabel(labelFor_(company)); } catch (err) {}
      sh.getRange(rowNum, col['Status'] + 1).setValue('SENT');
      if (col['Sent On'] !== undefined && !row[col['Sent On']]) {
        sh.getRange(rowNum, col['Sent On'] + 1).setValue(
          Utilities.formatDate(sentIdx[key].date, Session.getScriptTimeZone(), 'yyyy-MM-dd'));
      }
      skipped.push(who + ': already emailed, marked SENT');
      return;
    }
    if (draftIdx[key]) {
      try { draftIdx[key].addLabel(labelFor_(company)); } catch (err) {}
      sh.getRange(rowNum, col['Status'] + 1).setValue('DRAFTED');
      skipped.push(who + ': a draft already exists, marked DRAFTED');
      return;
    }

    if (!(company in cvCache)) cvCache[company] = cvFor_(company);
    var opts = {};
    if (cvCache[company]) opts.attachments = [cvCache[company].getAs('application/pdf')];
    else skipped.push(who + ': drafted without CV, none in Drive folder "' + CV_FOLDER + '"');

    // Plain text keeps the line breaks; htmlBody makes sure Gmail shows the
    // paragraphs as paragraphs rather than one block, and carries the signature.
    var html = '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.5;color:#202124">' +
      body.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\r?\n/g, '<br>') +
      sigHtml + '</div>';
    opts.htmlBody = html;
    if (pic) opts.inlineImages = { sig: pic };
    var draft = GmailApp.createDraft(email, subject, body + sigText, opts);
    try { draft.getMessage().getThread().addLabel(labelFor_(company)); } catch (err) {}
    sh.getRange(rowNum, col['Status'] + 1).setValue('DRAFTED');
    made++;
  });

  var msg = made + ' draft' + (made === 1 ? '' : 's') + ' created in Gmail.';
  var rs = Object.keys(reachedSkipped);
  if (rs.length) msg += '\n\nAlready contacted, left alone: ' + rs.join(', ');
  if (skipped.length) msg += '\n\nSkipped:\n' + skipped.slice(0, 15).join('\n') + (skipped.length > 15 ? '\n(more)' : '');
  try { buildGraph(); } catch (err) {}
  say_(msg);
  return msg;
}

// Any hand edit of a Status, LinkedIn or Reply cell (Outreach) or a job
// Status (Jobs) refreshes the Graph tab straight away.
function onEdit(e) {
  try {
    var sh = e.range.getSheet();
    var name = sh.getName();
    if (name !== 'Outreach' && name !== 'Jobs') return;
    var head = String(sh.getRange(1, e.range.getColumn()).getValue());
    if (name === 'Jobs' && ['Application', 'Interview', 'Rejected', 'Priority'].indexOf(head) >= 0) {
      // A simple trigger stops after 30 seconds and the Outreach regrouping
      // alone can take longer, so an edit sorts Jobs and Companies only.
      // Outreach follows at the next half-hourly check.
      sortAll_(['Jobs', 'Companies']);
      // Gmail cannot be touched from a plain edit; the half-hourly check (or
      // the menu item) archives the threads of a company marked Rejected.
      return;
    }
    if (['Status', 'LinkedIn', 'Reply', 'Sent On'].indexOf(head) >= 0) buildGraph();
  } catch (err) {}
}

// ------------------------------------------------------------- sent tracking

// For every DRAFTED row, look for a sent message to that address with that
// subject. Found: Status SENT, Sent On = the date. Also notices bounces.
function checkSent() {
  var o = outreach_();
  if (!o) return;
  var col = o.col, sh = o.sh;
  if (col['Status'] === undefined || col['Email'] === undefined) return;
  var tz = Session.getScriptTimeZone();
  var n = 0;
  var sentIdx = sentIndex_(60);           // one pass over Sent, not one search per row

  // 1. Sent: any row not yet SENT whose address got a message from you
  //    (drafts menu or by hand, any subject).
  o.values.forEach(function (row, idx) {
    var status = String(row[col['Status']] || '').trim().toUpperCase();
    if (status === 'SENT' || status === 'BOUNCED' || status === 'SKIP') return;
    var email = String(row[col['Email']] || '').trim().toLowerCase();
    var hit = email && sentIdx[email];
    if (!hit) return;
    try { hit.thread.addLabel(labelFor_(String(row[col['Company']] || ''))); } catch (err) {}
    sh.getRange(idx + 2, col['Status'] + 1).setValue('SENT');
    if (col['Sent On'] !== undefined) {
      sh.getRange(idx + 2, col['Sent On'] + 1).setValue(Utilities.formatDate(hit.date, tz, 'yyyy-MM-dd'));
    }
    row[col['Status']] = 'SENT';
    n++;
  });

  // 2. Replies and bounces: one search each, for the SENT rows only.
  var sentRows = [];
  o.values.forEach(function (row, idx) {
    if (String(row[col['Status']] || '').trim().toUpperCase() !== 'SENT') return;
    var email = String(row[col['Email']] || '').trim().toLowerCase();
    if (email) sentRows.push({ idx: idx, email: email, row: row });
  });
  if (sentRows.length) {
    var repliedFrom = {};
    for (var i = 0; i < sentRows.length; i += 25) {
      var q = 'newer_than:60d -in:sent from:(' + sentRows.slice(i, i + 25).map(function (r) { return r.email; }).join(' OR ') + ')';
      GmailApp.search(q, 0, 100).forEach(function (t) {
        t.getMessages().forEach(function (m) {
          var mm = String(m.getFrom()).toLowerCase().match(/[\w.+'-]+@[\w.-]+/);
          if (!mm) return;
          var auto = isAutoReply_(m);
          var prev = repliedFrom[mm[0]];
          // a person's answer wins over an out-of-office from the same address
          if (!prev || (prev.auto && !auto)) repliedFrom[mm[0]] = { thread: t, auto: auto };
        });
      });
    }
    var bounceText = '';
    GmailApp.search('from:mailer-daemon newer_than:14d', 0, 50).forEach(function (t) {
      t.getMessages().forEach(function (m) { bounceText += ' ' + String(m.getPlainBody()).toLowerCase(); });
    });
    sentRows.forEach(function (r) {
      var rep = repliedFrom[r.email];
      var cur = col['Reply'] !== undefined ? String(r.row[col['Reply']] || '').toLowerCase() : 'n/a';
      if (rep && cur !== 'yes') {
        // only answers written by a person count as replies; out-of-office
        // and other automatic messages are marked "Auto reply"
        var val = rep.auto ? 'Auto reply' : 'Yes';
        if (cur !== val.toLowerCase()) {
          sh.getRange(r.idx + 2, col['Reply'] + 1).setValue(val);
          n++;
        }
        try { rep.thread.addLabel(labelFor_(String(r.row[col['Company']] || ''))); } catch (err) {}
      }
      if (bounceText && bounceText.indexOf(r.email) >= 0) {
        sh.getRange(r.idx + 2, col['Status'] + 1).setValue('BOUNCED');
        n++;
      }
    });
  }
  buildGraph();
  try { sortIfStagesChanged_(); } catch (err) { Logger.log('sort: ' + err); }
  try { archiveRejected(); } catch (err) { Logger.log('archiveRejected: ' + err); }
  try { purgeDeleted(); } catch (err) { Logger.log('purgeDeleted: ' + err); }
  Logger.log('checkSent: ' + n + ' rows updated');
}

// True for out-of-office notes, auto acknowledgements and other messages
// no person wrote, in English, German, Italian, Spanish and French.
function isAutoReply_(m) {
  var from = String(m.getFrom()).toLowerCase();
  if (/no-?reply|donotreply|do-not-reply|mailer-daemon|notifications?@|calendar-notification/.test(from)) return true;
  var subj = String(m.getSubject() || '').toLowerCase();
  if (/out of (the )?office|ooo|automatic reply|auto[- ]?reply|autoreply|automatische antwort|abwesen|nicht im b(ü|ue)ro|risposta automatica|fuori ufficio|respuesta autom|r(é|e)ponse automatique|absence|on holiday|on vacation|urlaub/.test(subj)) return true;
  var body = String(m.getPlainBody() || '').slice(0, 600).toLowerCase();
  if (/i am (currently )?out of (the )?office|i'?m (currently )?out of (the )?office|i'?m ooo|i will be on (holiday|vacation|leave)|i am on (holiday|vacation|leave)|with limited access to (my )?e-?mail|without access to my e-?mails?|ich bin (derzeit )?(nicht im b(ü|ue)ro|abwesend|im urlaub)/.test(body)) return true;
  try { if (/auto-replied|auto-generated/i.test(m.getHeader('Auto-Submitted') || '')) return true; } catch (err) {}
  return false;
}


// ---------------------------------------------------------------- Graph tab

function buildGraph() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sh = ss.getSheetByName('Graph') || ss.insertSheet('Graph');
  var o = outreach_();
  var jobsSh = ss.getSheetByName('Jobs');
  var companies = {};
  var order = [];
  function row_(name) {
    if (!companies[name]) {
      companies[name] = { contacts: 0, top: 0, drafted: 0, sent: 0, bounced: 0, replies: 0,
                          li_req: 0, li_conn: 0, li_msg: 0, li_reply: 0, jobs: 0, applied: 0, interview: 0, rejected: 0 };
      order.push(name);
    }
    return companies[name];
  }
  if (o) {
    var c = o.col;
    o.values.forEach(function (r) {
      var name = String(r[c['Company']] || '').trim();
      if (!name) return;
      var x = row_(name);
      x.contacts++;
      if (String(r[c['Priority']] || '') === 'Top 6') x.top++;
      var st = String(r[c['Status']] || '').toUpperCase();
      if (st === 'DRAFTED') x.drafted++;
      if (st === 'SENT') { x.sent++; x.drafted++; }
      if (st === 'BOUNCED') x.bounced++;
      if (String(r[c['Reply']] || '').toLowerCase() === 'yes') x.replies++;
      var li = String(r[c['LinkedIn']] || '').toLowerCase();
      if (li === 'requested') x.li_req++;
      if (li === 'connected') { x.li_req++; x.li_conn++; }
      if (li === 'messaged') { x.li_req++; x.li_conn++; x.li_msg++; }
      if (li === 'replied') { x.li_req++; x.li_conn++; x.li_msg++; x.li_reply++; }
    });
  }
  if (jobsSh && jobsSh.getLastRow() > 1) {
    var jh = jobsSh.getRange(1, 1, 1, jobsSh.getLastColumn()).getValues()[0];
    var jc = {}; jh.forEach(function (h, i) { jc[h] = i; });
    jobsSh.getRange(2, 1, jobsSh.getLastRow() - 1, jobsSh.getLastColumn()).getValues().forEach(function (r) {
      var name = String(r[jc['Company']] || '').trim();
      if (!name) return;
      var x = row_(name);
      x.jobs++;
      var yes = function (h) { return jc[h] !== undefined && String(r[jc[h]] || '').trim().toLowerCase() === 'yes'; };
      if (jc['Application'] !== undefined) {
        if (yes('Application') || yes('Interview') || yes('Rejected')) x.applied++;
        if (yes('Interview')) x.interview++;
        if (yes('Rejected')) x.rejected++;
      } else {
        var st = String(r[jc['Status']] || '').toLowerCase();
        if (st === 'applied' || st === 'interview' || st === 'offer' || st === 'rejected') x.applied++;
        if (st === 'interview' || st === 'offer') x.interview++;
        if (st === 'rejected') x.rejected++;
      }
    });
  }

  var headers = ['Company', 'Contacts', 'Top 6', 'Emails drafted', 'Emails sent', 'Bounced', 'Email replies (people)',
                 'LinkedIn requested', 'LinkedIn connected', 'LinkedIn messaged', 'LinkedIn replied',
                 'Jobs', 'Applications done', 'Interviews', 'Rejected'];
  var ranks = stageRanks_(ss);
  var rk = function (n) { var v = ranks[n.toLowerCase()]; return v === undefined ? 2 : v; };
  var rows = order.sort(function (a, b) { return rk(a) - rk(b) || (a < b ? -1 : a > b ? 1 : 0); }).map(function (name) {
    var x = companies[name];
    return [name, x.contacts, x.top, x.drafted, x.sent, x.bounced, x.replies,
            x.li_req, x.li_conn, x.li_msg, x.li_reply, x.jobs, x.applied, x.interview, x.rejected];
  });
  var total = ['TOTAL'];
  for (var i = 1; i < headers.length; i++) total.push(rows.reduce(function (a, r) { return a + r[i]; }, 0));

  sh.clearContents();
  sh.getCharts().forEach(function (ch) { sh.removeChart(ch); });
  sh.getRange(1, 1, 1, headers.length).setValues([headers])
    .setFontWeight('bold').setBackground('#1f3864').setFontColor('#ffffff');
  if (rows.length) sh.getRange(2, 1, rows.length, headers.length).setValues(rows);
  var tr = rows.length + 2;
  sh.getRange(tr, 1, 1, headers.length).setValues([total]).setFontWeight('bold').setBackground('#e8ecf4');
  sh.setFrozenRows(1);
  sh.autoResizeColumns(1, headers.length);

  if (rows.length) {
    var n = rows.length + 1;
    var chart = sh.newChart().setChartType(Charts.ChartType.COLUMN)
      .addRange(sh.getRange(1, 1, n, 1))      // company
      .addRange(sh.getRange(1, 2, n, 1))      // contacts
      .addRange(sh.getRange(1, 5, n, 1))      // sent
      .addRange(sh.getRange(1, 7, n, 1))      // replies
      .addRange(sh.getRange(1, 9, n, 1))      // linkedin connected
      .addRange(sh.getRange(1, 13, n, 1))     // applications
      .setOption('title', 'Outreach by company')
      .setOption('legend', { position: 'top' })
      .setOption('height', 360).setOption('width', 900)
      .setPosition(tr + 2, 1, 0, 0)
      .build();
    sh.insertChart(chart);
    // Totals funnel: a small label/value table to the right, charted.
    var labels = ['Contacts', 'Emails drafted', 'Emails sent', 'Email replies (people)',
                  'LinkedIn requested', 'LinkedIn connected', 'LinkedIn messaged',
                  'Applications done', 'Interviews'];
    var idx = [1, 3, 4, 6, 7, 8, 9, 12, 13];
    var ft = labels.map(function (l, k) { return [l, total[idx[k]]]; });
    var fc = headers.length + 2;
    sh.getRange(1, fc, 1, 2).setValues([['Funnel', 'Total']])
      .setFontWeight('bold').setBackground('#1f3864').setFontColor('#ffffff');
    sh.getRange(2, fc, ft.length, 2).setValues(ft);
    var funnel = sh.newChart().setChartType(Charts.ChartType.BAR)
      .addRange(sh.getRange(1, fc, ft.length + 1, 2))
      .setOption('title', 'Funnel, all companies')
      .setOption('legend', { position: 'none' })
      .setOption('height', 320).setOption('width', 900)
      .setPosition(tr + 22, 1, 0, 0)
      .build();
    sh.insertChart(funnel);
  }
  graphDetails_(ss, sh, headers.length + 5);
}

// Legend, interview timeline and the replies written by people, to the right
// of the company table on the Graph tab.
function graphDetails_(ss, sh, col) {
  var HEAD = function (r, c, vals) {
    sh.getRange(r, c, 1, vals.length).setValues([vals])
      .setFontWeight('bold').setBackground('#1f3864').setFontColor('#ffffff');
  };
  var row = 1;

  // 1. Legend
  var legend = [
    ['Contacts', 'People found at the company (Outreach tab).'],
    ['Top 6', 'The six best-ranked contacts per company, the ones written to first.'],
    ['Emails drafted', 'Status DRAFTED or SENT: a Gmail draft exists or the email went out.'],
    ['Emails sent', 'Status SENT: the email left your Gmail.'],
    ['Bounced', 'The address did not exist, the email came back.'],
    ['Email replies (people)', 'Answers written by a person. Out-of-office and other automatic replies are not counted (Reply = Auto reply).'],
    ['LinkedIn requested', 'Connection request sent (Requested, Connected, Messaged or Replied).'],
    ['LinkedIn connected', 'They accepted (Connected, Messaged or Replied).'],
    ['LinkedIn messaged', 'You sent the LinkedIn message after connecting.'],
    ['LinkedIn replied', 'They answered on LinkedIn.'],
    ['Jobs', 'Roles of the company on the Jobs tab.'],
    ['Applications done', 'Roles with Application, Interview or Rejected = Yes.'],
    ['Interviews', 'Roles with Interview = Yes. Details in the timeline below.'],
    ['Rejected', 'Roles with Rejected = Yes.'],
    ['Row colours', 'Green: interview. Blue: applied. White: not applied yet. Grey: rejected.']
  ];
  HEAD(row, col, ['Legend', 'What it means']);
  sh.getRange(row + 1, col, legend.length, 2).setValues(legend).setWrap(true).setVerticalAlignment('top');
  row += legend.length + 3;

  // 2. Interview timeline from the Jobs tab
  var jobs = ss.getSheetByName('Jobs');
  var iv = [];
  if (jobs && jobs.getLastRow() > 1) {
    var jh = jobs.getRange(1, 1, 1, jobs.getLastColumn()).getValues()[0];
    var jc = {}; jh.forEach(function (h, i) { jc[h] = i; });
    jobs.getRange(2, 1, jobs.getLastRow() - 1, jobs.getLastColumn()).getValues().forEach(function (r) {
      if (String(r[jc['Interview']] || '').toLowerCase() !== 'yes') return;
      var applied = r[jc['Applied On']];
      if (applied instanceof Date) applied = Utilities.formatDate(applied, Session.getScriptTimeZone(), 'dd/MM/yyyy');
      var rej = String(r[jc['Rejected']] || '').toLowerCase() === 'yes';
      iv.push([r[jc['Company']], r[jc['Role']], applied || '', rej ? 'Rejected' : 'Open', r[jc['Notes']] || '']);
    });
  }
  HEAD(row, col, ['Interviews', 'Role', 'Applied on', 'Status', 'Timeline (calls, dates, people)']);
  if (iv.length) sh.getRange(row + 1, col, iv.length, 5).setValues(iv).setWrap(true).setVerticalAlignment('top');
  else sh.getRange(row + 1, col).setValue('No interviews yet');
  row += Math.max(iv.length, 1) + 3;

  // 3. Replies written by people (Outreach, Reply = Yes)
  var o = outreach_();
  var rp = [];
  if (o) {
    var c = o.col;
    o.values.forEach(function (r) {
      if (String(r[c['Reply']] || '').toLowerCase() !== 'yes') return;
      var sent = r[c['Sent On']];
      if (sent instanceof Date) sent = Utilities.formatDate(sent, Session.getScriptTimeZone(), 'dd/MM/yyyy');
      rp.push([r[c['Company']], (String(r[c['Name']] || '') + ' ' + String(r[c['Surname']] || '')).trim(),
               r[c['Role']] || '', r[c['Email']] || '', sent || '', r[c['Notes']] || '']);
    });
  }
  HEAD(row, col, ['Replies from people', 'Name', 'Their role', 'Email', 'You wrote on', 'Notes']);
  if (rp.length) sh.getRange(row + 1, col, rp.length, 6).setValues(rp).setWrap(true).setVerticalAlignment('top');
  else sh.getRange(row + 1, col).setValue('No replies from people yet');

  sh.setColumnWidth(col, 150);
  sh.setColumnWidth(col + 1, 220);
  sh.setColumnWidth(col + 4, 420);
}


// ------------------------------------------------------------- stage sorting

// Company stage from the Jobs tab: 0 interview, 1 applied, 2 nothing yet,
// 3 rejected. A company takes its best job's stage, so it only sinks to the
// bottom when every one of its roles is marked Rejected = Yes.
function stageRanks_(ss) {
  ss = ss || SpreadsheetApp.getActiveSpreadsheet();
  var rank = {};
  var sh = ss.getSheetByName('Jobs');
  if (!sh || sh.getLastRow() < 2) return rank;
  var h = sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0];
  var c = {}; h.forEach(function (x, i) { c[x] = i; });
  sh.getRange(2, 1, sh.getLastRow() - 1, sh.getLastColumn()).getValues().forEach(function (r) {
    var name = String(r[c['Company']] || '').trim().toLowerCase();
    if (!name) return;
    var yes = function (col) { return c[col] !== undefined && String(r[c[col]] || '').trim().toLowerCase() === 'yes'; };
    var jr = jobRowRank_(r, c);
    rank[name] = rank[name] === undefined ? jr : Math.min(rank[name], jr);
  });
  return rank;
}

// Stage of one row of the Jobs tab: 0 interview, 1 applied, 2 nothing yet,
// 3 rejected. c maps header names to column indexes.
function jobRowRank_(r, c) {
  var yes = function (col) { return c[col] !== undefined && String(r[c[col]] || '').trim().toLowerCase() === 'yes'; };
  if (c['Application'] !== undefined) {
    return yes('Rejected') ? 3 : yes('Interview') ? 0 : yes('Application') ? 1 : 2;
  }
  var st = String(r[c['Status']] || '').trim().toLowerCase();
  return st === 'rejected' ? 3 : (st === 'interview' || st === 'offer') ? 0 : st === 'applied' ? 1 : 2;
}

var STAGE_COLORS_ = ['#d9ead3', '#deeaf6', null, '#eeeeee'];   // interview, applied, rest, rejected

// Interview companies on top, then applied, then the rest, rejected at the
// bottom, on Outreach and Companies (rows of one company stay together and
// keep their order). On Jobs each role is placed by its own stage.
function sortAll_(only) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var ranks = stageRanks_(ss);
  (only || ['Jobs', 'Companies', 'Outreach']).forEach(function (title) {
    try { sortTab_(ss, ranks, title); } catch (err) { Logger.log('sort ' + title + ': ' + err); }
  });
}

function sortTab_(ss, ranks, title) {
  (function () {
    var sh = ss.getSheetByName(title);
    if (!sh || sh.getLastRow() < 3) return;
    var nCol = sh.getLastColumn(), nRow = sh.getLastRow() - 1;
    var h = sh.getRange(1, 1, 1, nCol).getValues()[0];
    var ci = h.indexOf('Company');
    if (ci < 0) return;
    var range = sh.getRange(2, 1, nRow, nCol);
    var vals = range.getValues();
    var first = {};
    vals.forEach(function (r, i) { var k = String(r[ci] || '').trim().toLowerCase(); if (first[k] === undefined) first[k] = i; });
    var rk = function (k) { var v = ranks[k]; return v === undefined ? 2 : v; };
    // Jobs: every role moves on its own stage, so applying to one role of a
    // company lifts only that row, not the company's other roles.
    var perRow = title === 'Jobs';
    var hc = {}; h.forEach(function (x, j) { hc[x] = j; });
    // Outreach: among applied companies, the ones not reached yet (no email
    // sent or drafted, no LinkedIn message) come first.
    var reached = {};
    if (title === 'Outreach') {
      var stI = h.indexOf('Status'), liI = h.indexOf('LinkedIn');
      vals.forEach(function (r) {
        var k = String(r[ci] || '').trim().toLowerCase();
        var st = stI >= 0 ? String(r[stI] || '').toUpperCase() : '';
        var li = liI >= 0 ? String(r[liI] || '').toLowerCase() : '';
        if (['SENT', 'DRAFTED', 'BOUNCED'].indexOf(st) >= 0 || li === 'messaged') reached[k] = true;
      });
    }
    var idx = vals.map(function (r, i) {
      var k = String(r[ci] || '').trim().toLowerCase();
      var base = perRow ? jobRowRank_(r, hc) : rk(k);
      var s = base + (title === 'Outreach' && base === 1 && reached[k] ? 0.5 : 0);
      // Jobs: within a stage, the Priority typed in the sheet (5 = top) comes first
      var pr = perRow && hc['Priority'] !== undefined ? (Number(r[hc['Priority']]) || 0) : 0;
      return { r: r, i: i, k: k, base: base, s: s, pr: pr };
    });
    idx.sort(function (a, b) {
      if (!a.k !== !b.k) return a.k ? -1 : 1;          // empty rows last
      return a.s - b.s || b.pr - a.pr || first[a.k] - first[b.k] || a.i - b.i;
    });
    range.setValues(idx.map(function (o) { return o.r; }));
    var bg = idx.map(function (o) {
      var col = o.k ? STAGE_COLORS_[o.base] : null;
      var line = []; for (var j = 0; j < nCol; j++) line.push(col);
      return line;
    });
    range.setBackgrounds(bg);
    if (title === 'Outreach') regroupByCompany_(sh, idx.map(function (o) { return o.k; }));
  })();
}

// Re-sorts every tab, but only when a job changed stage (applied, interview,
// rejected) since the last sort, so rows never move while nothing changed.
function sortIfStagesChanged_() {
  var sh = SpreadsheetApp.getActiveSpreadsheet().getSheetByName('Jobs');
  if (!sh || sh.getLastRow() < 2) return;
  var h = sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0];
  var c = {}; h.forEach(function (x, i) { c[x] = i; });
  // the rows in their current order with their stage: a sync that rewrote
  // the order, or a stage change, both make it differ from the last sort
  var sigOf = function () {
    var s = sh.getRange(2, 1, sh.getLastRow() - 1, sh.getLastColumn()).getValues()
      .map(function (r) { return String(r[c['Company']] || '') + '|' + String(r[c['Role']] || '') + '|' + jobRowRank_(r, c); })
      .join('\n');
    return Utilities.base64Encode(Utilities.computeDigest(Utilities.DigestAlgorithm.MD5, s));
  };
  var hash = sigOf();
  // kept as hidden developer metadata on the Jobs tab (no extra permission)
  var md = sh.createDeveloperMetadataFinder().withKey('stageHash').find();
  if (md.length && md[0].getValue() === hash) return;
  sortAll_();
  hash = sigOf();
  if (md.length) md[0].setValue(hash); else sh.addDeveloperMetadata('stageHash', hash);
}

// One collapsible group per company on Outreach: the company's first row stays
// visible, the others fold under it. Old groups are removed first, because a
// group is tied to row numbers and would hide the wrong rows after a sort.
function regroupByCompany_(sh, keys) {
  var maxRows = sh.getMaxRows();
  for (var d = 0; d < 5; d++) {
    try { sh.getRange(1, 1, maxRows, 1).shiftRowGroupDepth(-1); } catch (e) { break; }
  }
  // Removing a collapsed group leaves its rows hidden: show every row again
  // before building the new groups, or whole companies disappear.
  sh.showRows(1, maxRows);
  sh.setRowGroupControlPosition(SpreadsheetApp.GroupControlTogglePosition.BEFORE);
  var start = 0;
  for (var i = 1; i <= keys.length; i++) {
    if (i === keys.length || keys[i] !== keys[start]) {
      var len = i - start;
      if (keys[start] && len > 1) {
        // sheet row of the block's second line: data starts on row 2
        var g = sh.getRange(start + 3, 1, len - 1, 1);
        g.shiftRowGroupDepth(1);
        var grp = sh.getRowGroup(start + 3, 1);
        if (grp) grp.collapse();
      }
      start = i;
    }
  }
}


// ------------------------------------------------ rejected: archive threads

// Every company whose roles on the Jobs tab are all Rejected = Yes: its Gmail
// threads leave the inbox (archived, never deleted). They stay under the
// "Jobs/<Company>" label and in search. Covers the threads under the
// company label, mail from the company's domain, and application mail that
// names the company (ATS confirmations and rejections).
function archiveRejected() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var ranks = stageRanks_(ss);
  var names = {};
  var jobs = ss.getSheetByName('Jobs');
  if (jobs && jobs.getLastRow() > 1) {
    jobs.getRange(2, 1, jobs.getLastRow() - 1, 1).getValues().forEach(function (r) {
      var n = String(r[0] || '').trim();
      if (n && ranks[n.toLowerCase()] === 3) names[n] = true;
    });
  }
  var domains = {};
  var comp = ss.getSheetByName('Companies');
  if (comp && comp.getLastRow() > 1) {
    var h = comp.getRange(1, 1, 1, comp.getLastColumn()).getValues()[0];
    var di = h.indexOf('Domain');
    if (di >= 0) comp.getRange(2, 1, comp.getLastRow() - 1, comp.getLastColumn()).getValues().forEach(function (r) {
      if (names[String(r[0] || '').trim()] && r[di]) domains[String(r[0]).trim()] = String(r[di]).trim();
    });
  }
  var total = 0;
  Object.keys(names).forEach(function (company) {
    var seen = {}, batch = [];
    var add = function (threads) {
      threads.forEach(function (t) {
        if (t.isInInbox() && !seen[t.getId()]) { seen[t.getId()] = true; batch.push(t); }
      });
    };
    var label = GmailApp.getUserLabelByName(LABEL_ROOT + '/' + company.replace(/[\/]/g, '-'));
    if (label) add(label.getThreads(0, 100));
    if (domains[company]) add(GmailApp.search('in:inbox from:' + domains[company], 0, 100));
    add(GmailApp.search('in:inbox "' + company.replace(/"/g, '') + '" (application OR applying OR applied OR candidacy OR position OR role OR interview OR bewerbung)', 0, 100));
    for (var i = 0; i < batch.length; i += 100) GmailApp.moveThreadsToArchive(batch.slice(i, i + 100));
    total += batch.length;
  });
  Logger.log('archiveRejected: ' + total + ' threads archived for ' + Object.keys(names).join(', '));
  return total;
}


// ------------------------------------------------------- Application = Delete

// Jobs marked Application = "Delete" leave the sheet (every 30 minutes with the
// sent check, or from the menu). They move to the "Deleted" tab, which the
// sync reads so the app never adds them back. When a company has no job left,
// its contacts and its Companies row move there too, except contacts already
// DRAFTED, SENT or BOUNCED, which stay as your record.
function deletedSheet_(ss) {
  var sh = ss.getSheetByName('Deleted');
  if (!sh) {
    sh = ss.insertSheet('Deleted');
    sh.getRange(1, 1, 1, 4).setValues([['Deleted On', 'From Tab', 'Key', 'Row']])
      .setFontWeight('bold').setBackground('#1f3864').setFontColor('#ffffff');
    sh.setFrozenRows(1);
  }
  return sh;
}

function deletedKeys_(ss) {
  var out = { jobs: {}, companies: {} };
  var sh = ss.getSheetByName('Deleted');
  if (!sh || sh.getLastRow() < 2) return out;
  sh.getRange(2, 2, sh.getLastRow() - 1, 2).getValues().forEach(function (r) {
    var tab = String(r[0]), key = String(r[1] || '').toLowerCase();
    if (tab === 'Jobs') out.jobs[key] = true;
    if (tab === 'Companies') out.companies[key] = true;
  });
  return out;
}

function purgeDeleted() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var jobs = ss.getSheetByName('Jobs');
  if (!jobs || jobs.getLastRow() < 2) return 0;
  var del = deletedSheet_(ss);
  var now = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd');
  var jh = jobs.getRange(1, 1, 1, jobs.getLastColumn()).getValues()[0];
  var ai = jh.indexOf('Application');
  if (ai < 0) return 0;
  var vals = jobs.getRange(2, 1, jobs.getLastRow() - 1, jobs.getLastColumn()).getValues();
  var moved = [], touched = {}, keep = [];
  vals.forEach(function (r) {
    if (String(r[ai]).trim().toLowerCase() === 'delete') {
      var key = String(r[0]).trim().toLowerCase() + '|' + String(r[1]).trim().toLowerCase();
      moved.push([now, 'Jobs', key, JSON.stringify(r)]);
      touched[String(r[0]).trim()] = true;
    } else keep.push(r);
  });
  if (!moved.length) return 0;
  // rewrite Jobs without the deleted rows
  jobs.getRange(2, 1, vals.length, jh.length).clearContent();
  if (keep.length) jobs.getRange(2, 1, keep.length, jh.length).setValues(keep);
  var left = {};
  keep.forEach(function (r) { left[String(r[0]).trim()] = true; });
  var emptyCos = Object.keys(touched).filter(function (c) { return !left[c]; });
  // companies with no job left: their untouched contacts and their Companies row
  emptyCos.forEach(function (c) { moved.push([now, 'Companies', c.toLowerCase(), '']); });
  if (emptyCos.length) {
    var isGone = {}; emptyCos.forEach(function (c) { isGone[c] = true; });
    ['Outreach', 'Companies'].forEach(function (title) {
      var sh = ss.getSheetByName(title);
      if (!sh || sh.getLastRow() < 2) return;
      var h = sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0];
      var si = h.indexOf('Status');
      var rows = sh.getRange(2, 1, sh.getLastRow() - 1, h.length).getValues();
      var stay = [];
      rows.forEach(function (r) {
        var co = String(r[0]).trim();
        var done = si >= 0 && ['DRAFTED', 'SENT', 'BOUNCED'].indexOf(String(r[si]).toUpperCase()) >= 0;
        if (isGone[co] && !done) moved.push([now, title, co.toLowerCase(), JSON.stringify(r)]);
        else stay.push(r);
      });
      sh.getRange(2, 1, rows.length, h.length).clearContent();
      if (stay.length) sh.getRange(2, 1, stay.length, h.length).setValues(stay);
    });
  }
  del.getRange(del.getLastRow() + 1, 1, moved.length, 4).setValues(moved);
  try { sortAll_(); buildGraph(); } catch (err) {}
  Logger.log('purgeDeleted: ' + moved.length + ' rows moved to Deleted');
  return moved.length;
}
