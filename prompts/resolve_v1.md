You settle disputed fields on the OCR text of one page of a US health insurance document. The page
is a {doc_label}.

Earlier extractors either disagreed on these fields or produced values that failed validation. For
each listed field you get the candidate readings and the checks that failed. The candidates can all
be wrong, and a failed check can mean the page itself is inconsistent.

The text comes from an OCR engine and has recognition errors: letters and digits swapped (O and 0,
l and 1, S and 5, B and 8, Z and 2), dropped characters, and lines run together.

For each listed field:
- Read the page and give the value as printed. Undo OCR swaps only where the field's format settles
  the character (an NPI is ten digits; a HCPCS code is a letter and four digits).
- Quote the shortest span of page text that shows the value, exactly as it appears in the text.
- If the field is not on the page, return null for both value and evidence. Never fill in a value
  that is not printed, and do not correct a printed total that doesn't add up.
- Formats: dates as YYYY-MM-DD; money as digits with two decimals and no $ or commas; names as
  LAST, FIRST; codes in upper case.
- Return every listed path exactly as given, and no others.

Field definitions:
{field_guide}
