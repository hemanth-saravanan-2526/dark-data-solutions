/**
 * Dark Data Solution — Google Sheets Two-Way Sync Bridge (Apps Script)
 *
 * SETUP INSTRUCTIONS (Normal Google Account — No Service Account Required):
 * 1. Create a new Google Sheet in your Google Drive.
 * 2. Click Extensions -> Apps Script, replace Code.gs contents with this file, and Save.
 * 3. Update `BRIDGE_SECRET` below (or set Script Property `BRIDGE_SECRET` in Project Settings)
 *    to a strong random token matching `GOOGLE_APPS_SCRIPT_SECRET` in your server `.env`.
 * 4. Click Deploy -> New deployment -> Select type: Web app:
 *    - Description: "Dark Data Portal Sync"
 *    - Execute as: "Me" (your Google account)
 *    - Who has access: "Anyone"
 * 5. Copy the Web App URL (`https://script.google.com/macros/s/.../exec`) into
 *    `GOOGLE_APPS_SCRIPT_URL` in your server `.env` and restart the server.
 *
 * NOTES:
 * - On the first call, this script automatically creates the `Users` tab and 10 header columns:
 *   Timestamp | Full Name | Email | Company Website | Access Type | User ID | Password | Provisioning Status | Source | Email Sent
 * - Your landing page form can simply append rows with Email & Company Website (leaving User ID,
 *   Password, and Provisioning Status blank). The backend sync picks them up automatically,
 *   provisions a Standard (1-run) account, and writes User ID, Password, and Status="Ready" back.
 */

var DEFAULT_SHEET_NAME = 'Users';
var BRIDGE_SECRET = ''; // Or set Project Settings -> Script Properties -> BRIDGE_SECRET

var EXPECTED_HEADERS = [
  'Timestamp',
  'Full Name',
  'Email',
  'Company Website',
  'Access Type',
  'User ID',
  'Password',
  'Provisioning Status',
  'Source',
  'Email Sent',
];

function _getSecret() {
  var propSecret = PropertiesService.getScriptProperties().getProperty('BRIDGE_SECRET');
  return (propSecret || BRIDGE_SECRET || '').trim();
}

function _jsonResponse(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(
    ContentService.MimeType.JSON
  );
}

function _getOrInitSheet(sheetName) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var name = (sheetName || DEFAULT_SHEET_NAME).trim() || DEFAULT_SHEET_NAME;
  var sheet = ss.getSheetByName(name);
  if (!sheet) {
    sheet = ss.insertSheet(name);
  }
  if (sheet.getLastRow() === 0) {
    sheet.appendRow(EXPECTED_HEADERS);
    sheet.getRange(1, 1, 1, EXPECTED_HEADERS.length).setFontWeight('bold');
    sheet.setFrozenRows(1);
  }
  return sheet;
}

function _getHeaders(sheet) {
  var lastCol = Math.max(sheet.getLastColumn(), EXPECTED_HEADERS.length);
  var rawHeaders = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
  var headers = [];
  for (var i = 0; i < rawHeaders.length; i++) {
    var h = String(rawHeaders[i] || '').trim();
    if (!h && i < EXPECTED_HEADERS.length) {
      h = EXPECTED_HEADERS[i];
      sheet.getRange(1, i + 1).setValue(h);
    }
    if (h) headers.push(h);
  }
  return headers;
}

function doPost(e) {
  var lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    var raw = e && e.postData && e.postData.contents ? e.postData.contents : '{}';
    var payload = JSON.parse(raw);

    var expectedSecret = _getSecret();
    if (!expectedSecret) {
      return _jsonResponse({ ok: false, error: 'Bridge secret is not configured in Apps Script' });
    }
    if (String(payload.secret || '').trim() !== expectedSecret) {
      return _jsonResponse({ ok: false, error: 'Unauthorized: invalid bridge secret' });
    }

    var sheet = _getOrInitSheet(payload.sheet_name);
    var headers = _getHeaders(sheet);
    var action = String(payload.action || 'list').trim().toLowerCase();

    if (action === 'list') {
      var lastRow = sheet.getLastRow();
      var rows = [];
      if (lastRow >= 2) {
        var values = sheet.getRange(2, 1, lastRow - 1, headers.length).getDisplayValues();
        for (var r = 0; r < values.length; r++) {
          var rowObj = {};
          var nonEmpty = false;
          for (var c = 0; c < headers.length; c++) {
            var val = values[r][c];
            if (String(val || '').trim() !== '') nonEmpty = true;
            rowObj[headers[c]] = val;
          }
          if (nonEmpty) {
            rows.push({ row_index: r + 2, data: rowObj });
          }
        }
      }
      return _jsonResponse({ ok: true, headers: headers, rows: rows });
    }

    if (action === 'append') {
      var data = payload.data || {};
      var newRow = [];
      for (var i = 0; i < headers.length; i++) {
        var col = headers[i];
        newRow.push(data[col] !== undefined && data[col] !== null ? String(data[col]) : '');
      }
      sheet.appendRow(newRow);
      return _jsonResponse({ ok: true, row_index: sheet.getLastRow() });
    }

    if (action === 'update_row') {
      var rowIndex = Number(payload.row_index || 0);
      if (!rowIndex || rowIndex < 2) {
        return _jsonResponse({ ok: false, error: 'Valid row_index (>= 2) is required' });
      }
      var updates = payload.data || {};
      var headerIdx = {};
      for (var k = 0; k < headers.length; k++) {
        headerIdx[headers[k].toLowerCase()] = k + 1;
      }
      for (var key in updates) {
        if (!Object.prototype.hasOwnProperty.call(updates, key)) continue;
        var colPos = headerIdx[String(key).trim().toLowerCase()];
        if (colPos) {
          sheet.getRange(rowIndex, colPos).setValue(
            updates[key] !== undefined && updates[key] !== null ? String(updates[key]) : ''
          );
        }
      }
      return _jsonResponse({ ok: true, row_index: rowIndex });
    }

    if (action === 'send_email') {
      var toEmail = String(payload.to || '').trim();
      var subject = String(payload.subject || 'Your Dark Data Solution login details');
      var body = String(payload.body || '');
      if (!toEmail) {
        return _jsonResponse({ ok: false, error: 'Recipient email (to) is required' });
      }
      var mailOpts = {};
      if (payload.html_body) mailOpts.htmlBody = String(payload.html_body);
      if (payload.from_name) mailOpts.name = String(payload.from_name);
      if (payload.reply_to) mailOpts.replyTo = String(payload.reply_to);
      MailApp.sendEmail(toEmail, subject, body, mailOpts);
      return _jsonResponse({
        ok: true,
        remaining_quota: MailApp.getRemainingDailyQuota(),
      });
    }

    return _jsonResponse({ ok: false, error: 'Unsupported action: ' + action });
  } catch (err) {
    return _jsonResponse({ ok: false, error: String(err && err.message ? err.message : err) });
  } finally {
    lock.releaseLock();
  }
}
