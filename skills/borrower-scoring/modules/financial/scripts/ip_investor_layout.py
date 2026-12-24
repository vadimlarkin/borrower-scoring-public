"""Approved compact IP layout, including a loan-specific payment scenario."""
import os
import tempfile
from decimal import Decimal
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
from reportlab.pdfbase.pdfmetrics import stringWidth
from render_dashboard import (PAPER_W,PAPER_H,PALE,BLUE,register_fonts,draw_logo,
                              rect,rule,label,text_box,date_label,amount)
from ip_cashflow_report import fmt,draw_monthly_receipts
from check_terminology import check_file


SHORT_MONTHS = ('янв', 'фев', 'мар', 'апр', 'май', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек')


def calendar_month(month, short=False):
    if short:
        return f'{SHORT_MONTHS[int(month[5:])-1]} {month[2:4]}'
    return month[5:]+'.'+month[2:4]


def render_prepared(r, destination, font_dir=None):
    register_fonts(font_dir)
    target=Path(destination);target.parent.mkdir(parents=True,exist_ok=True)
    fd,temporary=tempfile.mkstemp(suffix='.pdf',dir=str(target.parent));os.close(fd)
    def box(text,x,top,width,height,size=9,bold=False):
        text_box(c,text,x,PAPER_H-top-height,width,height,size,bold=bold)
    target_layout = r['layout_version'] == 'ip-target-1.0'

    def val(fact):
        value = fact['value']
        return Decimal(str(value)) if target_layout and value is not None else value

    def total(side):
        value = r['calculations'][side+'_total']
        return Decimal(value) if target_layout and value is not None else value

    def money(value):return ('0' if value==0 else fmt(value))+' млн ₽' if value is not None else '—'
    def percent(value):
        if value is None:
            return '—'
        display = format(value.normalize(), 'f') if target_layout else f'{value:g}'
        return display.replace('.', ',') + '%'
    def counted(value, singular, few, many):
        count = int(value)
        word = singular if count%10==1 and count%100!=11 else few if count%10 in (2,3,4) and count%100 not in (12,13,14) else many
        return f'{count} {word}'
    def centered(text,left,top,width,size=8,bold=False):
        length=stringWidth(text,'BodyBold' if bold else 'Body',size)
        label(c,left+(width-length)/2,top,text,size,bold,width=width-2)
    try:
        c=Canvas(temporary,pagesize=(PAPER_W,PAPER_H),invariant=1,pageCompression=1)
        c.setTitle('Анализ финансового состояния / '+r['borrower_name']);c.setAuthor('ВБетон');c.setSubject(r['layout_version'])
        rect(c,0,0,PAPER_W,PAPER_H,'#FFFFFF');draw_logo(c)
        label(c,559,33,('ОБРАЗЕЦ / УСЛОВНЫЕ ДАННЫЕ' if r['fictional'] else 'ФИНАНСОВЫЙ АНАЛИЗ')+' / '+date_label(r['assessment_date']),7.5,True,True,width=350)
        rule(c,36,56,559);label(c,36,79,'Анализ финансового состояния',22,True)
        label(c,36,100,r['borrower_name']+', ИНН '+r['inn'],10.5,True,width=523)
        loan=r['loan'];term=val(loan['term_months'])
        rect(c,36,111,523,35,PALE);rect(c,36,111,3,35,BLUE)
        if target_layout:
            borrower_rate = val(loan.get('borrower_rate_pct', {'value': None}))
            investor_rate = val(loan['investor_rate_pct'])
            nominal = val(loan['display_rate_pct']) if 'display_rate_pct' in loan else (borrower_rate if borrower_rate is not None else investor_rate)
            rate = percent(nominal)+(' годовых' if nominal is not None else '')
            requested = val(loan.get('requested_term_months', {'value': None}))
            months = term if term is not None else requested
            duration = '—' if months is None else counted(months, 'месяц', 'месяца', 'месяцев')
            planned = loan.get('planned_repayment_date', {}).get('value')
            if term is None and loan.get('maturity_date', {}).get('value'):
                duration = 'до '+date_label(loan['maturity_date']['value'])
            if planned:
                days = val(loan['planned_days_to_repayment'])
                duration = counted(days, 'день', 'дня', 'дней') if days is not None else 'до '+date_label(planned)
            principal = val(loan['principal'])
            main = ' / '.join((fmt(principal)+' млн ₽' if principal is not None else '—', 'Ставка по займу '+rate, duration))
            label(c,48,133,main,11.4,True,width=499)
        else:
            rate = percent(val(loan['investor_rate_pct']))+' годовых'
            main='Новый заём '+amount(val(loan['principal']))+'  /  Инвесторам '+rate+'  /  '+('срок —' if term is None else counted(term, 'месяц', 'месяца', 'месяцев'))
            label(c,48,126,main.replace('.',','),12,True,width=499)
            repayment={'end':'Проценты и основной долг в конце срока.','schedule':'Погашение по согласованному графику.','unknown':''}[loan['repayment']]
            label(c,48,140,'Эффективная ставка '+percent(val(loan['effective_investor_rate_pct']))+'. '+repayment,8.3,width=499)
        project=r['project']
        if target_layout:
            description = (project['description']['value'] or 'Назначение займа —').rstrip('.')+'.'
            bank = project['escrow_bank']['value']
            security = project['security']['value'] or '—'
        else:
            description = project['description']['text']+'. На строительство '+amount(val(loan['net_proceeds']))+', комиссия '+amount(val(loan['commission']))+'.'
            bank = project['escrow_bank']
            security = project['security']['text']
        repayment = []
        if target_layout:
            for key, title in (('interest_repayment', 'Проценты'), ('principal_repayment', 'Основной долг'),
                               ('early_repayment', 'План досрочного погашения')):
                value = loan.get(key, {}).get('value')
                if value:
                    repayment.append(f'{title} — {value.rstrip(chr(46))}')
        if repayment:
            description += ' ' + '; '.join(repayment) + '.'
        box(description,36,154,523,24,8.6)
        rect(c,36,184,523,34,PALE)
        escrow_value = val(project['escrow'])
        if target_layout and escrow_value is None and not bank:
            label(c,44,194,'Планируемый залог',8.2,True,width=507)
            box(security,44,197,507,23,8.3)
        else:
            label(c,44,197,'Эскроу заказчика' + (' / '+bank if bank else ''),8.2,True,width=245)
            escrow='—' if escrow_value is None else f'{escrow_value:,.0f}'.replace(',',' ')+' ₽'
            label(c,44,212,escrow,11.5,True,width=245)
            box(security,310,191,241,25,8.6)
        scope=r['bank_scope'];p=r['period']
        count, accounts = scope['operations_count'], len(scope['accounts'])
        if target_layout:
            operation = ('операция' if count % 10 == 1 and count % 100 != 11
                         else 'операции' if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14)
                         else 'операций')
            account = 'представленному счёту' if accounts % 10 == 1 and accounts % 100 != 11 else 'представленным счетам'
        else:
            operation, account = 'операций', 'представленным счетам'
        intro = 'Проанализирована' if operation == 'операция' else 'Проанализировано'
        label(c,36,233,f'{intro} {count} {operation} по {accounts} {account} за период с '+date_label(p['start'])+' по '+date_label(p['end']),8.3,width=523)
        debt_label = 'Подтверждённый долг по БКИ*' if target_layout else 'Долг по кредитному отчёту'
        overdue_label = 'Просроченный долг по БКИ*' if target_layout else 'Просрочка по кредитному отчёту'
        cards=[('Выручка от основного вида деятельности',r['flows']['revenue']),(debt_label,r['bki']['total']),(overdue_label,r['bki']['overdue'])]
        for i,(title,fact) in enumerate(cards):
            x=36+177*i;rect(c,x,244,169,51,PALE);box(title,x+10,251,149,23,8.7,True)
            label(c,x+10,286,money(val(fact)),17,True,width=149)
        label(c,36,316,'Денежные потоки',12,True)
        sides=[(36,'Поступления',[('revenue','Выручка от основного вида деятельности'),('received_loans','Полученные кредиты и займы'),('own_in','Собственные средства и переводы'),('other_in','Прочие поступления')]),
               (310,'Списания',[('debt_payments','Выплаты по кредитам и займам' + ('**' if target_layout else '')),('payroll','Заработная плата' + (' (не выделена)' if target_layout and val(r['flows']['payroll']) is None else '')),('suppliers','Поставщики'),('taxes','Налоги'),('own_out','Переводы на свои счета'),('other_out','Прочие списания')])]
        for x,title,rows in sides:
            rect(c,x,324,249,17,PALE);label(c,x+8,336,title,9,True)
            if target_layout:
                rows = [(key, title) for key, title in rows if key != 'payroll' or val(r['flows'][key]) is not None]
            for i,(key,title) in enumerate(rows):
                top=354+14*i;label(c,x+8,top,title,7.4,width=157)
                label(c,x+241,top,money(val(r['flows'][key])),9.3,True,True,width=82);rule(c,x,top+4,x+249)
            label(c,x+8,444,'Итого',9,True)
            label(c,x+241,444,money(total('inflows' if x==36 else 'outflows')),10.3,True,True,width=100)
        misc=r['misc_breakdown']
        if target_layout:
            amounts = [(title, val(misc[key])) for key, title in (
                ('fees_services', 'комиссии и обслуживание'), ('card', 'списания по карте'),
                ('penalties', 'штрафы и пени'),
            )]
            details = ', '.join(title+' '+fmt(amount)+' млн ₽' for title, amount in amounts if amount)
            if details:
                box('Прочие списания включают '+details+'.',36,454,523,18,7.7)
        else:
            box('Прочие списания: Комиссии и обслуживание '+fmt(val(misc['fees_services']))+'; Карта '+fmt(val(misc['card']))+'; Штрафы и пени '+fmt(val(misc['penalties']))+' млн ₽.',36,454,523,18,7.7)
        draw_monthly_receipts(c,r,485,22,title='Выручка от основного вида деятельности по месяцам',
                              compact_labels=target_layout)
        if target_layout and 'debt_balances' in r:
            label(c,36,582,'Остатки основного долга по кредитам и займам',10.5,True)
            balances = r['debt_balances']
            platform = [row for row in balances if row['group'] == 'platform' and row['value'] is not None]
            right = 291 if platform else 559
            groups = [('bank', 'Банки'), ('nonbank', 'Небанковские кредиторы'), ('related', 'Связанные лица')]
            for index, (group, title) in enumerate(groups):
                top = 590+14*index
                entries = [row for row in balances if row['group'] == group]
                parts = [(' · '.join(filter(None, (row.get('label'), date_label(row['as_of'])))) + '  ' + money(val(row)))
                         for row in entries]
                if len(entries) == 1:
                    entry = entries[0]
                    caption = ' · '.join(filter(None,(title, entry.get('label'), date_label(entry['as_of']))))
                    label(c,42,top+9,caption,8.0,width=right-130)
                    label(c,right-8,top+9,money(val(entry)),9.5,True,True,width=85)
                else:
                    box(title + ' · ' + ('; '.join(parts) if parts else '—'),42,top,right-46,14,7.6)
                rule(c,36,top+13,right)
            if platform:
                rect(c,310,589,249,43,PALE);rect(c,310,589,3,43,BLUE)
                label(c,320,601,'Займы ВБетон · остаток основного долга',8.5,True,width=229)
                details = '; '.join(date_label(row['as_of'])+'  '+money(val(row)) for row in platform)
                box(details,320,604,229,24,9)
        else:
            label(c,36,582,'Фактические выплаты по кредитам и займам за период',10.5,True)
            pay=r['debt_payments']
            for y,key,title in [(601,'bank','Банковские кредиторы'),(619,'nonbank','Небанковские кредиторы')]:
                label(c,44,y,title,8.6,width=140);label(c,283,y,money(val(pay[key])),10.5,True,True,width=100);rule(c,36,y+4,291)
            if target_layout or val(pay['own_platform']) is not None and val(pay['own_platform'])>0:
                rect(c,310,591,249,37,PALE);rect(c,310,591,3,37,BLUE)
                label(c,320,603,'История работы с '+pay['platform_name'],9.1,True,width=229)
                number = val(pay['platform_contracts'])
                if number is not None:
                    count = int(number)
                    caption='По '+str(count)+(' договору' if count%10==1 and count%100!=11 else ' договорам')+' получено выплат'
                    label(c,320,616,caption,7,width=128)
                    if not target_layout:
                        label(c,320,625,'Включено в '+fmt(val(pay['nonbank']))+' млн ₽ небанковских выплат',6.8,width=229)
                else:
                    label(c,320,616,'Подтверждённые выплаты',7,width=128)
                label(c,550,616,money(val(pay['own_platform'])),11.7,True,True,width=100)
        load=r['credit_load']
        schedule = load.get('documented_schedules') if target_layout else None
        heading = 'Платежи по действующим обязательствам' if schedule else load['heading']
        label(c,36,648,heading,12,True,width=523)
        caption = load['caption']
        previous_obligations = target_layout and load.get('basis') in {'known_six_months', 'known_to_planned_repayment'}
        if target_layout and load.get('extrapolated') and not previous_obligations:
            caption += ' Регулярные платежи продолжены по сценарию.'
        if schedule:
            caption = "Платежи по " + counted(schedule['contract_count'], 'графику', 'графикам', 'графикам') + " за указанный период."
        label(c,36,661,caption,7.8,width=523)
        regular=load['regular_monthly_rub'];count=load['regular_contracts'];months=load['period_months']
        stats=[('Регулярно по '+str(count)+(' договору' if count%10==1 and count%100!=11 else ' договорам') if count else 'Регулярные платежи',
                f'{Decimal(regular):,.0f}'.replace(',',' ')+' ₽/мес.' if regular is not None else '—'),
               ('Всего за '+str(months)+' '+('месяц' if months%10==1 and months%100!=11 else 'месяца' if months%10 in (2,3,4) and months%100 not in (12,13,14) else 'месяцев') if months else 'Всего за период',
                money(Decimal(load['total_rub'])) if load['total_rub'] is not None else '—')]
        if previous_obligations and count:
            stats[0] = (f'Регулярные платежи по {count} '+('договору' if count % 10 == 1 and count % 100 != 11 else 'договорам'), stats[0][1])
        monthly = r.get('monthly_reference')
        if monthly is not None:
            stats[0] = (monthly['label'], f"{Decimal(monthly['value']):,.0f}".replace(',', ' ')+' ₽' if monthly['value'] is not None else '—')
        if target_layout:
            if load['status'] == 'partial':
                stats[1] = ('Всего за период (известная часть)', stats[1][1])
            if schedule:
                stats[1] = ('Всего по графикам за период', money(Decimal(schedule['total_rub'])))
            stats.reverse()
        for i,(title,display) in enumerate(stats):
            x=36+265.5*i;rect(c,x,670,257.5,37,PALE)
            label(c,x+8,682,title,7.8,True,width=241.5);label(c,x+8,700,display,14.5,True,width=241.5)
        calendar=(schedule or load)['calendar'];bucket=load['calendar_bucket_months']
        heading=('График платежей' if schedule else 'Календарный план погашения')+('' if bucket==1 else ' / периоды по '+str(bucket)+' мес.')
        if target_layout:
            heading += ' (млн ₽)'
        else:
            label(c,559,720,'млн ₽',7,right=True)
        label(c,36,720,heading,9.2,True,width=480)
        if calendar:
            step=523/len(calendar)
            for i,entry in enumerate(calendar):
                x=36+i*step
                start, end = entry['start_month'], entry['end_month']
                display = calendar_month(start, target_layout)
                if end != start:
                    display += '-' + calendar_month(end, target_layout)
                size = 7.7
                if target_layout:
                    size *= min(1, (step-2)/stringWidth(display, 'BodyBold', size))
                rect(c,x,729,step,16,PALE);centered(display,x,740,step,size,True)
                value=entry['included_rub']
                centered('—' if value is None else fmt(Decimal(value)),x,759,step,9,True)
        else:
            label(c,36,750,'—',9)
        if target_layout:
            stamp = r['bki']['report_date']
            bki_note = '* БКИ: бюро кредитных историй.'
            if stamp:
                bki_note += ' Использован отчёт от '+date_label(stamp)+'.'
            rating = val(r['bki'].get('rating', {'value': None}))
            rating_max = val(r['bki'].get('rating_max', {'value': None}))
            if rating is not None:
                bureau = r['bki'].get('bureau') or 'БКИ'
                bki_note += f' Рейтинг {bureau} {int(rating)}'
                if rating_max is not None:
                    bki_note += f' из {int(rating_max)}'
                bki_note += '.'
            label(c,36,778,bki_note,7,width=523)
            label(c,36,788,'** В выплатах учтены основной долг и проценты. В выписках они могут идти одной суммой.',7,width=523)
        elif r['bki']['report_date']:
            label(c,36,778,'Кредитный отчёт от '+date_label(r['bki']['report_date']),8,width=523)
        c.showPage();c.save();check_file(temporary);os.replace(temporary,target)
    except Exception:
        Path(temporary).unlink(missing_ok=True);raise
    return r
