// A small local model can say it made a picture when it made none. Only looked for when the picture tool was offered
// and no tool ran, in a chat that is about pictures. The reply is never taken away: a note is added under it.

export const NO_PICTURE_LINE = "No new picture was made this time. To make one, press Make another on a picture's card, or ask again.";

const THING = "(?:picture|image|drawing|illustration|painting|photo)s?";
const NEW = "(?:(?:new|updated)\\s+)?";
const DONE = "(?:made|created|generated|drawn|rendered|shown|displayed|attached|updated|ready)";
// What may follow the thing: the end of the sentence, or words about this picture. "The image processing code" is not it.
const ENDS = String.raw`(?=\s*(?:$|[.!:,*_]|(?:of|showing|for you|below|above|in the chat)\b))`;
const OPENING = String.raw`^\W*(?:(?:sure|okay|ok|done|great)\W+)?`;
const CLAIMS = [
  new RegExp(String.raw`\bI(?:'ve| have)?\s+(?:just\s+|now\s+)?(?:made|created|generated|drawn|drew|rendered|updated|attached)\s+(?:you\s+)?(?:(?:a|an|the|your|this|another)\s+)?${NEW}${THING}${ENDS}`, "i"),
  new RegExp(String.raw`${OPENING}here(?:'s| is| are)\s+(?:(?:your|the|a|an)\s+)?${NEW}${THING}${ENDS}`, "i"),
  new RegExp(String.raw`${OPENING}(?:the|your)\s+${NEW}${THING}(?:\s+of\s[^.!?\n]{0,40}?)?\s+(?:is|are|has been|have been)\s+(?:now\s+)?${DONE}(?:\s+(?:and\s+(?:shown|attached|displayed)|in the chat|below|above|now|for you))*\W*$`, "i"),
];
const DENIAL = /\b(?:no|not|never|cannot|can't|couldn't|wasn't|isn't|hasn't|haven't|unable|if|once|when)\b/i;

export function falsePictureClaim(reply: string, prompt: string, chatHasPicture: boolean): boolean {
  if (!chatHasPicture && !/\b(?:picture|draw|drawing|painting|illustration|photo|image)\b/i.test(prompt)) return false;
  // Code is not the model speaking.
  const said = reply.replace(/```[\s\S]*?(?:```|$)/g, "\n");
  return said.split(/(?<=[.!?])\s+|\n+/).some((sentence) => !DENIAL.test(sentence) && CLAIMS.some((claim) => claim.test(sentence)));
}
