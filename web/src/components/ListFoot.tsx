// The foot of a list card whose list is whole in the browser (no pager): how many rows show of how
// many there are, and the order when the user chose one. Nothing until the list has loaded.
export default function ListFoot({
  shown,
  total,
  noun,
  order,
}: {
  shown: number
  total: number | null
  // The thing counted, one and several: ['pipeline', 'pipelines'].
  noun: [string, string]
  // The chosen order in words ("Name, A to Z"), or none for the server's.
  order?: string | null
}) {
  if (total === null) return null
  const word = total === 1 ? noun[0] : noun[1]
  return (
    <div className="list-foot">
      <span>
        {shown === total
          ? `${total.toLocaleString('en-US')} ${word}`
          : `${shown.toLocaleString('en-US')} of ${total.toLocaleString('en-US')} ${word}`}
      </span>
      {order && <span>Sorted: {order}</span>}
    </div>
  )
}
