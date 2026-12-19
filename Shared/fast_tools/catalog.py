"""Machine-readable contracts for test clients and future function-call transports."""
FIELDS={
    'day':{'type':'string','description':'today, tomorrow, next (agenda only), or YYYY-MM-DD'},
    'limit':{'type':'integer','minimum':1,'maximum':20},
    'child':{'type':'string'},'entity':{'type':'string'},
    'state':{'type':'string','enum':['on','off']},'request_id':{'type':'string','minLength':1},
}
CONTRACTS={
    'clock.get':('Current London time',[],[]),
    'agenda.get':('Upcoming Family calendar events',['day','limit'],[]),
    'school.get_day':('Dated timetable, first lesson and kit',['child','day'],['child']),
    'homework.get_status':('Dated assignments and last verified completion; absence is unknown',['child','day'],['child']),
    'home.get_state':('Cached allowlisted device state',['entity'],['entity']),
    'home.set_state':('Admit an idempotent allowlisted light command; queued is not verified success',['entity','state','request_id'],['entity','state','request_id']),
    'weather.get':('Dated hourly temperature and supplied rain/sun information',['day'],[]),
    'requests.get_status':('Read this client’s existing receipts without resubmission',['request_id'],[]),
}
def catalog(policy):
    return [{'name':name,'description':description,'parameters':{'type':'object','properties':{key:FIELDS[key] for key in fields},'required':required,'additionalProperties':False}}
            for name,(description,fields,required) in CONTRACTS.items()
            if name.split('.')[0] in policy.scopes and (name!='home.set_state' or 'home.write' in policy.scopes)]
