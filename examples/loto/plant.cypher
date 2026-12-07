// Mutagraph quickstart fixture.
//
// A small lockout/tagout (LOTO) program for one plant, linked to the verbatim
// text of 29 CFR 1910.147 (eCFR, US government work, public domain; retrieved
// 2026-12-07, version 2026-11-01). The plant data is synthetic.
//
// This is the *example* store: it is smaller than the benchmark fixture and
// includes a real blind spot on purpose, so `mutagraph survivors --unguarded`
// has something honest to show a judge on the first run.
//
// Load it with:
//   relate --database examples/loto/plant.rl --mode envelope < examples/loto/plant.cypher
//
// Every node has a unique `uid`; every relationship has a unique `rid`.

CREATE
// --- verbatim clauses ------------------------------------------------------
 (c4:Clause  {uid:'CL-c4i',  cite:'1910.147(c)(4)(i)',
   text:'Procedures shall be developed, documented and utilized for the control of potentially hazardous energy when employees are engaged in the activities covered by this section.'}),
 (c6:Clause  {uid:'CL-c6i',  cite:'1910.147(c)(6)(i)',
   text:'The employer shall conduct a periodic inspection of the energy control procedure at least annually to ensure that the procedure and the requirements of this standard are being followed.'}),
 (c6a:Clause {uid:'CL-c6iA', cite:'1910.147(c)(6)(i)(A)',
   text:'The periodic inspection shall be performed by an authorized employee other than the one(s) utilizing the energy control procedure being inspected.'}),
 (c8:Clause  {uid:'CL-c8',   cite:'1910.147(c)(8)',
   text:'Lockout or tagout shall be performed only by the authorized employees who are performing the servicing or maintenance.'}),
 (d4:Clause  {uid:'CL-d4i',  cite:'1910.147(d)(4)(i)',
   text:'Lockout or tagout devices shall be affixed to each energy isolating device by authorized employees.'}),

// --- the plant ------------------------------------------------------------
 (m1:Machine {uid:'M1', name:'200t hydraulic press', cordAndPlug:false}),
 (m2:Machine {uid:'M2', name:'Conveyor line B',      cordAndPlug:false}),
 (m3:Machine {uid:'M3', name:'Ribbon mixer',         cordAndPlug:false}),
 (m4:Machine {uid:'M4', name:'Bench grinder',        cordAndPlug:true}),

 (es1:EnergySource {uid:'ES1', kind:'hydraulic',  magnitude:'3000 psi'}),
 (es2:EnergySource {uid:'ES2', kind:'electrical', magnitude:'480 V'}),
 (es3:EnergySource {uid:'ES3', kind:'electrical', magnitude:'480 V'}),
 (es4:EnergySource {uid:'ES4', kind:'gravity',    magnitude:'take-up weight 140 kg'}),
 (es5:EnergySource {uid:'ES5', kind:'electrical', magnitude:'240 V'}),

 (id1:IsolationDevice {uid:'ID1', tag:'V-101 hydraulic valve'}),
 (id2:IsolationDevice {uid:'ID2', tag:'DS-1 disconnect'}),
 (id3:IsolationDevice {uid:'ID3', tag:'DS-2 disconnect'}),
 (id4:IsolationDevice {uid:'ID4', tag:'B-2 mechanical block'}),
 (id5:IsolationDevice {uid:'ID5', tag:'DS-3 disconnect'}),

 (p1:Procedure {uid:'P1', title:'Press LOTO',     revised:date('2026-01-15')}),
 (p2:Procedure {uid:'P2', title:'Conveyor B LOTO', revised:date('2025-06-01')}),
 (p3:Procedure {uid:'P3', title:'Mixer LOTO',     revised:date('2026-07-01')}),

 (e1:Employee {uid:'E1', name:'Ava Ortiz',  role:'authorized'}),
 (e2:Employee {uid:'E2', name:'Ben Okafor', role:'affected'}),
 (e3:Employee {uid:'E3', name:'Chen Li',    role:'authorized'}),
 (e4:Employee {uid:'E4', name:'Dana Roy',   role:'authorized'}),

 (in1:Inspection {uid:'IN1', date:date('2026-05-14')}),
 (in2:Inspection {uid:'IN2', date:date('2026-02-20')}),
 (in3:Inspection {uid:'IN3', date:date('2026-09-02')}),

 (l1:Lock {uid:'L1', serial:'RED-0001'}),
 (l2:Lock {uid:'L2', serial:'RED-0002'}),
 (l3:Lock {uid:'L3', serial:'RED-0003'}),
 (l4:Lock {uid:'L4', serial:'RED-0004'}),

 (wo1:WorkOrder {uid:'WO1', date:date('2026-11-03'), task:'replace press ram seal'}),
 (wo2:WorkOrder {uid:'WO2', date:date('2026-11-10'), task:'re-tension conveyor belt'}),
 (wo3:WorkOrder {uid:'WO3', date:date('2026-11-20'), task:'clear mixer paddle jam'}),

// --- what powers what, and what isolates it -------------------------------
 (m1)-[:HAS_SOURCE {rid:'r01'}]->(es1), (m1)-[:HAS_SOURCE {rid:'r02'}]->(es2),
 (m2)-[:HAS_SOURCE {rid:'r03'}]->(es3), (m2)-[:HAS_SOURCE {rid:'r04'}]->(es4),
 (m3)-[:HAS_SOURCE {rid:'r05'}]->(es5),

 (es1)-[:ISOLATED_BY {rid:'r06'}]->(id1), (es2)-[:ISOLATED_BY {rid:'r07'}]->(id2),
 (es3)-[:ISOLATED_BY {rid:'r08'}]->(id3), (es4)-[:ISOLATED_BY {rid:'r09'}]->(id4),
 (es5)-[:ISOLATED_BY {rid:'r10'}]->(id5),

 (p1)-[:COVERS {rid:'r11'}]->(m1), (p2)-[:COVERS {rid:'r12'}]->(m2),
 (p3)-[:COVERS {rid:'r13'}]->(m3),
 (p1)-[:ISOLATES {rid:'r14'}]->(id1), (p1)-[:ISOLATES {rid:'r15'}]->(id2),
 (p2)-[:ISOLATES {rid:'r16'}]->(id3), (p2)-[:ISOLATES {rid:'r17'}]->(id4),
 (p3)-[:ISOLATES {rid:'r18'}]->(id5),

 (p1)-[:IMPLEMENTS {rid:'r19'}]->(c4), (p2)-[:IMPLEMENTS {rid:'r20'}]->(c4),
 (p3)-[:IMPLEMENTS {rid:'r21'}]->(c4),

// --- inspections, training, work ------------------------------------------
 (in1)-[:OF {rid:'r22'}]->(p1), (in2)-[:OF {rid:'r23'}]->(p2),
 (in3)-[:OF {rid:'r24'}]->(p3),
 (e3)-[:INSPECTED {rid:'r25'}]->(in1), (e1)-[:INSPECTED {rid:'r26'}]->(in2),
 (e3)-[:INSPECTED {rid:'r27'}]->(in3),
 (in1)-[:SATISFIES {rid:'r28'}]->(c6), (in2)-[:SATISFIES {rid:'r29'}]->(c6),
 (in3)-[:SATISFIES {rid:'r30'}]->(c6),

 (e1)-[:TRAINED_ON {rid:'r31', date:date('2026-02-01')}]->(p1),
 (e1)-[:TRAINED_ON {rid:'r32', date:date('2026-07-15')}]->(p3),
 (e3)-[:TRAINED_ON {rid:'r33', date:date('2026-03-10')}]->(p1),
 (e3)-[:TRAINED_ON {rid:'r34', date:date('2025-08-20')}]->(p2),
 (e4)-[:TRAINED_ON {rid:'r35', date:date('2025-09-05')}]->(p2),
 (e4)-[:TRAINED_ON {rid:'r36', date:date('2026-08-01')}]->(p3),

// The affected-employee notification edge. Nothing in checks.json reads
// AFFECTED_BY — that is the deliberate blind spot this example exposes.
 (e2)-[:AFFECTED_BY {rid:'r37'}]->(m1),

 (l1)-[:ASSIGNED_TO {rid:'r38'}]->(e1), (l2)-[:ASSIGNED_TO {rid:'r39'}]->(e3),
 (l3)-[:ASSIGNED_TO {rid:'r40'}]->(e4), (l4)-[:ASSIGNED_TO {rid:'r41'}]->(e1),

 (wo1)-[:ON {rid:'r42'}]->(m1), (wo2)-[:ON {rid:'r43'}]->(m2),
 (wo3)-[:ON {rid:'r44'}]->(m3),
 (wo1)-[:USES {rid:'r45'}]->(p1), (wo2)-[:USES {rid:'r46'}]->(p2),
 (wo3)-[:USES {rid:'r47'}]->(p3),
 (e1)-[:PERFORMED {rid:'r48'}]->(wo1), (e4)-[:PERFORMED {rid:'r49'}]->(wo2),
 (e1)-[:PERFORMED {rid:'r50'}]->(wo3), (e4)-[:PERFORMED {rid:'r51'}]->(wo3),

 (l1)-[:LOCKED {rid:'r52', wo:'WO1'}]->(id1), (l4)-[:LOCKED {rid:'r53', wo:'WO1'}]->(id2),
 (l3)-[:LOCKED {rid:'r54', wo:'WO2'}]->(id3), (l2)-[:LOCKED {rid:'r55', wo:'WO2'}]->(id4),
 (l1)-[:LOCKED {rid:'r56', wo:'WO3'}]->(id5), (l3)-[:LOCKED {rid:'r57', wo:'WO3'}]->(id5)
