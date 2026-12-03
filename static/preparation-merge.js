/* Three-way preparation merge, invoked only after explicit review. IDs never become object keys. */
(function(root) {
  const clone = value => JSON.parse(JSON.stringify(value));
  const stable = value => JSON.stringify(value, (_key, item) => item && !Array.isArray(item) && typeof item === 'object'
    ? Object.fromEntries(Object.entries(item).sort(([a],[b]) => a.localeCompare(b))) : item);
  const same = (a,b) => stable(a) === stable(b);
  function fields(base,mine,latest,excluded) {
    const result=clone(latest);
    for (const key of new Set([...Object.keys(base),...Object.keys(mine)])) {
      if (excluded.includes(key) || same(base[key],mine[key])) continue;
      if (mine[key] === undefined) delete result[key]; else result[key]=clone(mine[key]);
    }
    return result;
  }
  function rows(base,mine,latest,idKey,mergeRow,localWins=false) {
    const b=new Map(base.map(row=>[row[idKey],row])), m=new Map(mine.map(row=>[row[idKey],row]));
    const l=new Map(latest.map(row=>[row[idKey],clone(row)]));
    for (const id of b.keys()) if (!m.has(id)) l.delete(id);
    for (const [id,row] of m) {
      if (!b.has(id)) {
        if (l.has(id) && !localWins) throw new Error('A new entry already exists. Check the saved request before applying it again.');
        l.set(id,clone(row));
      } else if (!same(row,b.get(id))) {
        if (!l.has(id)) {
          if (!localWins) throw new Error('An entry you edited was removed. Keep your text and review it before creating a new entry.');
          l.set(id,clone(row));
        } else l.set(id,mergeRow(b.get(id),row,l.get(id)));
      }
    }
    const orderChanged=!same(base.map(row=>row[idKey]),mine.map(row=>row[idKey]));
    const order=orderChanged ? [...mine.map(row=>row[idKey]),...latest.map(row=>row[idKey])] :
      [...latest.map(row=>row[idKey]),...mine.map(row=>row[idKey])];
    const seen=new Set();
    return order.filter(id=>l.has(id)&&!seen.has(id)&&seen.add(id)).map(id=>l.get(id));
  }
  function merge(base,mine,latest,localWins=false) {
    const result=fields(base,mine,latest,['service_programs']);
    result.service_programs=rows(base.service_programs,mine.service_programs,latest.service_programs,'id',(b,m,l)=>{
      const row=fields(b,m,l,['id','items']);
      row.items=rows(b.items,m.items,l.items,'item_id',(b,m,l)=>fields(b,m,l,['item_id']),localWins);
      return row;
    },localWins);
    return result;
  }
  if (typeof module !== 'undefined' && module.exports) module.exports=merge;
  else root.mergePreparationEdits=merge;
})(typeof window !== 'undefined' ? window : globalThis);
