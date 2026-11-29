const gbp = new Intl.NumberFormat('en-GB', { style: 'currency', currency: 'GBP' })

export function formatOrderTotal(totalMinor: number): string {
  const pennies = BigInt(totalMinor)
  const fraction = (pennies % 100n).toString().padStart(2, '0')
  return gbp.formatToParts(pennies / 100n)
    .map((part) => part.type === 'fraction' ? fraction : part.value)
    .join('')
}
