"""Select the full-report layout without changing the saved input."""

from report_schema import ReportError


def route(raw, requested):
    if not isinstance(raw, dict):
        raise ReportError('report: требуется объект')
    if raw.get('mode') != 'full':
        if requested == 'extended':
            raise ReportError('--extended доступен для полного отчёта')
        return None
    composition = raw.get('composition')
    special = 'escrow_layout' in raw.get('working_copy', {})
    if special:
        return 'escrow-working'
    if requested == 'extended' and composition == 'investor':
        raise ReportError('--extended несовместим с закреплённым составом investor')
    if composition == 'investor':
        return 'investor'
    if requested == 'standard' and 'publication_version' in raw:
        return 'investor'
    if requested == 'archive':
        return 'archive'
    return 'extended'


def readiness(data, contents, selected):
    """The layout decision does not change source or credit readiness."""
    final_blockers = []
    chart = contents.get('collateral_chart')
    if chart and not chart['ready']:
        final_blockers.append('collateral_chart_missing')
    if selected == 'escrow-working':
        final_blockers.append('escrow_working_layout')
    if (selected != 'escrow-working' and data.get('archive_tables', {}).get('checks')
            and not data.get('working_copy', {}).get('findings')):
        final_blockers.append('document_findings_missing')
    verified = 'publication_version' in data
    return {
        'route': selected,
        'publication_verified': verified,
        'data_status': data['data_status'],
        'ready': verified and data['data_status'] == 'documented' and not final_blockers
                 and not contents.get('unprocessed_documents'),
        'final_checks_pass': not final_blockers,
        'final_blockers': final_blockers,
    }
