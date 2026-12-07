// FROZEN FIXTURE. Do not edit; eval.sh checks eval/frozen/SHA256SUMS.
// A small, fully compliant lockout/tagout (LOTO) program for one plant, linked to the
// verbatim text of 29 CFR 1910.147 (eCFR, public domain, fetched 2026-12-07, version 2026-11-01).
// Every node has a unique `uid`; every relationship has a unique `rid`.
// The clean graph passes every check in eval/frozen/checks.json; mutants are measured against it.
CREATE
 (c4:Clause  {uid:'CL-c4i',  cite:'1910.147(c)(4)(i)',  text:'Procedures shall be developed, documented and utilized for the control of potentially hazardous energy when employees are engaged in the activities covered by this section.'}),
 (c5:Clause  {uid:'CL-c5ii', cite:'1910.147(c)(5)(ii)', text:'Lockout devices and tagout devices shall be singularly identified; shall be the only devices(s) used for controlling energy; shall not be used for other purposes'}),
 (c6:Clause  {uid:'CL-c6i',  cite:'1910.147(c)(6)(i)',  text:'The employer shall conduct a periodic inspection of the energy control procedure at least annually to ensure that the procedure and the requirements of this standard are being followed.'}),
 (c6a:Clause {uid:'CL-c6iA', cite:'1910.147(c)(6)(i)(A)', text:'The periodic inspection shall be perfomed by an authorized employee other than the ones(s) utilizing the energy control procedure being inspected.'}),
 (c7:Clause  {uid:'CL-c7iiiA', cite:'1910.147(c)(7)(iii)(A)', text:'Retraining shall be provided for all authorized and affected employees whenever there is a change in their job assignments, a change in machines, equipment or processes that present a new hazard, or when there is a change in the energy control procedures.'}),
 (c8:Clause  {uid:'CL-c8',   cite:'1910.147(c)(8)',     text:'Lockout or tagout shall be performed only by the authorized employees who are performing the servicing or maintenance.'}),
 (d4:Clause  {uid:'CL-d4i',  cite:'1910.147(d)(4)(i)',  text:'Lockout or tagout devices shall be affixed to each energy isolating device by authorized employees.'}),
 (a2:Clause  {uid:'CL-a2iiiA', cite:'1910.147(a)(2)(iii)(A)', text:'Work on cord and plug connected electric equipment for which exposure to the hazards of unexpected energization or start up of the equipment is controlled by the unplugging of the equipment from the energy source and by the plug being under the exclusive control of the employee performing the servicing or maintenance.'}),

 (m1:Machine {uid:'M1', name:'200t hydraulic press', cordAndPlug:false}),
 (m2:Machine {uid:'M2', name:'Conveyor line B', cordAndPlug:false}),
 (m3:Machine {uid:'M3', name:'Ribbon mixer', cordAndPlug:false}),
 (m4:Machine {uid:'M4', name:'Bench grinder', cordAndPlug:true}),

 (es1:EnergySource {uid:'ES1', kind:'hydraulic', magnitude:'3000 psi'}),
 (es2:EnergySource {uid:'ES2', kind:'electrical', magnitude:'480 V'}),
 (es3:EnergySource {uid:'ES3', kind:'electrical', magnitude:'480 V'}),
 (es4:EnergySource {uid:'ES4', kind:'gravity', magnitude:'take-up weight 140 kg'}),
 (es5:EnergySource {uid:'ES5', kind:'electrical', magnitude:'240 V'}),
 (es6:EnergySource {uid:'ES6', kind:'pneumatic', magnitude:'90 psi'}),
 (es7:EnergySource {uid:'ES7', kind:'electrical', magnitude:'120 V'}),

 (id1:IsolationDevice {uid:'ID1', tag:'V-101 hydraulic valve'}),
 (id2:IsolationDevice {uid:'ID2', tag:'DS-1 disconnect'}),
 (id3:IsolationDevice {uid:'ID3', tag:'DS-2 disconnect'}),
 (id4:IsolationDevice {uid:'ID4', tag:'B-2 mechanical block'}),
 (id5:IsolationDevice {uid:'ID5', tag:'DS-3 disconnect'}),
 (id6:IsolationDevice {uid:'ID6', tag:'V-301 air valve'}),

 (p1:Procedure {uid:'P1', title:'Press LOTO', revised:date('2026-01-15')}),
 (p2:Procedure {uid:'P2', title:'Conveyor B LOTO', revised:date('2025-06-01')}),
 (p3:Procedure {uid:'P3', title:'Mixer LOTO', revised:date('2026-07-01')}),

 (e1:Employee {uid:'E1', name:'Ava Ortiz', role:'authorized'}),
 (e2:Employee {uid:'E2', name:'Ben Okafor', role:'affected'}),
 (e3:Employee {uid:'E3', name:'Chen Li', role:'authorized'}),
 (e4:Employee {uid:'E4', name:'Dana Roy', role:'authorized'}),

 (in1:Inspection {uid:'IN1', date:date('2026-05-14')}),
 (in2:Inspection {uid:'IN2', date:date('2026-02-20')}),
 (in3:Inspection {uid:'IN3', date:date('2026-09-02')}),

 (l1:Lock {uid:'L1', serial:'RED-0001'}),
 (l2:Lock {uid:'L2', serial:'RED-0002'}),
 (l3:Lock {uid:'L3', serial:'RED-0003'}),
 (l4:Lock {uid:'L4', serial:'RED-0004'}),
 (l5:Lock {uid:'L5', serial:'RED-0005'}),

 (wo1:WorkOrder {uid:'WO1', date:date('2026-11-03'), task:'replace press ram seal'}),
 (wo2:WorkOrder {uid:'WO2', date:date('2026-11-10'), task:'re-tension conveyor belt'}),
 (wo3:WorkOrder {uid:'WO3', date:date('2026-11-20'), task:'clear mixer paddle jam'}),

 (m1)-[:HAS_SOURCE {rid:'r01'}]->(es1), (m1)-[:HAS_SOURCE {rid:'r02'}]->(es2),
 (m2)-[:HAS_SOURCE {rid:'r03'}]->(es3), (m2)-[:HAS_SOURCE {rid:'r04'}]->(es4),
 (m3)-[:HAS_SOURCE {rid:'r05'}]->(es5), (m3)-[:HAS_SOURCE {rid:'r06'}]->(es6),
 (m4)-[:HAS_SOURCE {rid:'r07'}]->(es7),
 (m4)-[:EXEMPT_UNDER {rid:'r08'}]->(a2),

 (es1)-[:ISOLATED_BY {rid:'r09'}]->(id1), (es2)-[:ISOLATED_BY {rid:'r10'}]->(id2),
 (es3)-[:ISOLATED_BY {rid:'r11'}]->(id3), (es4)-[:ISOLATED_BY {rid:'r12'}]->(id4),
 (es5)-[:ISOLATED_BY {rid:'r13'}]->(id5), (es6)-[:ISOLATED_BY {rid:'r14'}]->(id6),

 (p1)-[:COVERS {rid:'r15'}]->(m1), (p2)-[:COVERS {rid:'r16'}]->(m2), (p3)-[:COVERS {rid:'r17'}]->(m3),
 (p1)-[:ISOLATES {rid:'r18'}]->(id1), (p1)-[:ISOLATES {rid:'r19'}]->(id2),
 (p2)-[:ISOLATES {rid:'r20'}]->(id3), (p2)-[:ISOLATES {rid:'r21'}]->(id4),
 (p3)-[:ISOLATES {rid:'r22'}]->(id5), (p3)-[:ISOLATES {rid:'r23'}]->(id6),
 (p1)-[:IMPLEMENTS {rid:'r24'}]->(c4), (p2)-[:IMPLEMENTS {rid:'r25'}]->(c4), (p3)-[:IMPLEMENTS {rid:'r26'}]->(c4),

 (in1)-[:OF {rid:'r27'}]->(p1), (in2)-[:OF {rid:'r28'}]->(p2), (in3)-[:OF {rid:'r29'}]->(p3),
 (e3)-[:INSPECTED {rid:'r30'}]->(in1), (e1)-[:INSPECTED {rid:'r31'}]->(in2), (e3)-[:INSPECTED {rid:'r32'}]->(in3),
 (in1)-[:SATISFIES {rid:'r33'}]->(c6), (in2)-[:SATISFIES {rid:'r34'}]->(c6), (in3)-[:SATISFIES {rid:'r35'}]->(c6),

 (e1)-[:TRAINED_ON {rid:'r36', date:date('2026-02-01')}]->(p1),
 (e1)-[:TRAINED_ON {rid:'r37', date:date('2026-07-15')}]->(p3),
 (e3)-[:TRAINED_ON {rid:'r38', date:date('2026-03-10')}]->(p1),
 (e3)-[:TRAINED_ON {rid:'r39', date:date('2025-08-20')}]->(p2),
 (e4)-[:TRAINED_ON {rid:'r40', date:date('2025-09-05')}]->(p2),
 (e4)-[:TRAINED_ON {rid:'r41', date:date('2026-08-01')}]->(p3),
 (e2)-[:AFFECTED_BY {rid:'r42'}]->(m1),

 (l1)-[:ASSIGNED_TO {rid:'r43'}]->(e1), (l2)-[:ASSIGNED_TO {rid:'r44'}]->(e3),
 (l3)-[:ASSIGNED_TO {rid:'r45'}]->(e4), (l4)-[:ASSIGNED_TO {rid:'r46'}]->(e1),
 (l5)-[:ASSIGNED_TO {rid:'r47'}]->(e4),

 (wo1)-[:ON {rid:'r48'}]->(m1), (wo2)-[:ON {rid:'r49'}]->(m2), (wo3)-[:ON {rid:'r50'}]->(m3),
 (wo1)-[:USES {rid:'r51'}]->(p1), (wo2)-[:USES {rid:'r52'}]->(p2), (wo3)-[:USES {rid:'r53'}]->(p3),
 (e1)-[:PERFORMED {rid:'r54'}]->(wo1), (e4)-[:PERFORMED {rid:'r55'}]->(wo2),
 (e1)-[:PERFORMED {rid:'r56'}]->(wo3), (e4)-[:PERFORMED {rid:'r57'}]->(wo3),

 (l1)-[:LOCKED {rid:'r58', wo:'WO1'}]->(id1), (l4)-[:LOCKED {rid:'r59', wo:'WO1'}]->(id2),
 (l3)-[:LOCKED {rid:'r60', wo:'WO2'}]->(id3), (l5)-[:LOCKED {rid:'r61', wo:'WO2'}]->(id4),
 (l1)-[:LOCKED {rid:'r62', wo:'WO3'}]->(id5), (l3)-[:LOCKED {rid:'r63', wo:'WO3'}]->(id6)
